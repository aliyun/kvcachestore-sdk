# SPDX-License-Identifier: Apache-2.0
import ctypes
import gc
import threading
import weakref

import pytest
from conftest import Allocator, Native

from mooncake_vllm_connector.arena import Arena, object_batches
from mooncake_vllm_connector.config import DummyConfig
from mooncake_vllm_connector.runtime import CopyFailure, LocalCopier
from mooncake_vllm_connector.store import (
    _RETAINED,
    ProtocolFailure,
    SessionUnavailable,
    StagedStore,
)


def test_defaults_and_original_full_shm_registration(session):
    config = DummyConfig("host:50052")
    assert config.local_buffer_size == 16 * 1024**2
    assert config.read_buffer_size == config.write_buffer_size == 128 * 1024**2
    assert config.load_async is True and config.cache_prefix == "auto"
    assert session.native.setup_calls == [(0, 16 * 1024**2, "127.0.0.1:50052")]
    assert session.native.registered == session.allocator.allocations
    assert len(session.native.registered) == 2
    assert session.store.read_arena.base != session.store.write_arena.base


@pytest.mark.parametrize(
    "field,value",
    [
        ("load_async", False),
        ("load_async", "true"),
        ("load_async", 1),
        ("local_buffer_size", 0),
        ("read_buffer_size", -1),
        ("write_buffer_size", True),
        ("read_buffer_size", "128MiB"),
        ("cache_prefix", ""),
        ("real_client_address", ""),
        ("real_client_address", "host:99999"),
    ],
)
def test_invalid_config(field, value):
    values = {"real_client_address": "host:50052", field: value}
    with pytest.raises(ValueError):
        DummyConfig(**values)


@pytest.mark.parametrize("result", [-1, -900, -901, None, True])
def test_prefix_control_failure_does_not_poison_data_arenas(session, result):
    session.native.prefix_result = result
    with pytest.raises(ProtocolFailure):
        session.store.register_key_prefixes(["model@tp_rank:0@"])
    assert session.store.state == "open"
    assert not session.store.read_arena.leased
    assert not session.store.write_arena.leased
    assert session.store.close() == 0
    assert len(session.allocator.freed) == 2


def test_prefix_control_success_and_closed_admission(session):
    prefixes = ["model@tp_rank:0@", "model@tp_rank:1@"]
    session.store.register_key_prefixes(prefixes)
    assert session.native.prefix_calls == [prefixes]
    assert session.store.close() == 0
    with pytest.raises(SessionUnavailable):
        session.store.register_key_prefixes(prefixes)
    assert session.native.prefix_calls == [prefixes]


def test_custom_pool_rejected():
    with pytest.raises(ValueError):
        DummyConfig.from_extra(
            {"real_client_address": "host:1", "custom_mem_pool": "NVLINK"}
        )


def test_cpu_every_byte_roundtrip_and_packing(session):
    # Small arena forces 16 complete objects. Every possible byte appears,
    # with separate data/scale/padding regions in each object.
    source = bytes(range(256))
    src = session.region(source)
    dst = session.region(b"\xaa" * 256)
    keys = [f"unrelated-model-{i}" for i in range(16)]
    addresses = [[src + i * 16, src + i * 16 + 9, src + i * 16 + 13] for i in range(16)]
    sizes = [[9, 4, 3] for _ in keys]
    assert (
        session.store.batch_put_from_multi_buffers(keys, addresses, sizes) == [0] * 16
    )
    assert len(session.native.put_calls) == 8
    assert b"".join(session.native.objects[key] for key in keys) == source
    destinations = [
        [dst + i * 16, dst + i * 16 + 9, dst + i * 16 + 13] for i in range(16)
    ]
    assert (
        session.store.batch_get_into_multi_buffers(keys, destinations, sizes)
        == [16] * 16
    )
    assert ctypes.string_at(dst, 256) == source
    assert len(session.native.get_calls) == 8
    assert not session.store.read_arena.leased and not session.store.write_arena.leased
    assert session.allocator.freed == []
    assert session.native.registered == session.allocator.allocations


def test_noncontiguous_segments_and_batch_boundaries(session):
    first, scale, padding = (
        session.region(data) for data in (b"a" * 11, b"b" * 3, b"P" * 4)
    )
    addresses = [[first, scale, padding], [first], [padding], [first, scale]]
    sizes = [[11, 3, 4], [11], [4], [11, 3]]
    assert (
        session.store.batch_put_from_multi_buffers(
            ["a", "b", "c", "d"], addresses, sizes
        )
        == [0] * 4
    )
    assert [call[0] for call in session.native.put_calls] == [["a", "b"], ["c", "d"]]
    assert session.native.objects["a"] == b"a" * 11 + b"b" * 3 + b"P" * 4
    assert object_batches([18, 11, 4, 14], 32) == [(0, 2), (2, 4)]


@pytest.mark.parametrize(
    "plan",
    [
        (["a"], [], []),
        (["a"], [[]], [[]]),
        (["a"], [[123]], [[-1]]),
        (["a"], [[123, 124]], [[1]]),
    ],
)
def test_invalid_plan_never_submits(session, plan):
    with pytest.raises(ValueError):
        session.store.batch_put_from_multi_buffers(*plan)
    assert not session.native.put_calls
    assert session.store.state == "open"


def test_oversized_object_rejects_entire_plan_before_put(session):
    source = session.region(b"a" * 40)
    with pytest.raises(ValueError):
        session.store.batch_put_from_multi_buffers(
            ["small", "large"], [[source], [source]], [[1], [40]]
        )
    assert not session.native.put_calls
    assert session.store.state == "open"


@pytest.mark.parametrize(
    "result", [[], [1], [5], [3], [True], [4, 4], [-800], [-900], [-901]]
)
def test_get_strict_count_total_and_uncertain_errors(session, result):
    dst = session.region(b"XXXX")
    session.native.objects["k"] = b"data"
    session.native.get_result = result
    with pytest.raises(ProtocolFailure):
        session.store.batch_get_into_multi_buffers(["k"], [[dst]], [[4]])
    assert ctypes.string_at(dst, 4) == b"XXXX"
    assert session.store.state == "quarantined"
    assert session.store.read_arena.leased
    assert not session.allocator.freed
    with pytest.raises(SessionUnavailable):
        session.store.batch_put_from_multi_buffers(["k"], [[dst]], [[4]])
    assert len(session.native.setup_calls) == 1


def test_validate_whole_response_before_scatter(session):
    dst = session.region(b"XXXXYYYY")
    session.native.objects.update(a=b"data", b=b"short")
    with pytest.raises(ProtocolFailure):
        session.store.batch_get_into_multi_buffers(
            ["a", "b"], [[dst], [dst + 4]], [[4], [4]]
        )
    assert ctypes.string_at(dst, 8) == b"XXXXYYYY"


@pytest.mark.parametrize("result", [[4], [-800], [-900], [-901], [], [0, 0]])
def test_put_success_is_zero_not_bytes(session, result):
    src = session.region(b"data")
    session.native.put_result = result
    with pytest.raises(ProtocolFailure):
        session.store.batch_put_from_multi_buffers(["k"], [[src]], [[4]])
    assert session.store.state == "quarantined"
    assert session.store.write_arena.leased


def test_deterministic_miss_never_copies_and_arena_is_reusable(session):
    dst = session.region(b"XXXXYYYY")
    session.native.objects["present"] = b"data"
    assert session.store.batch_get_into_multi_buffers(
        ["present", "missing"], [[dst], [dst + 4]], [[4], [4]]
    ) == [4, -500]
    assert ctypes.string_at(dst, 8) == b"dataYYYY"
    assert session.store.state == "open"
    assert not session.store.read_arena.leased


@pytest.mark.parametrize("put", [True, False])
def test_timeout_exception_quarantines_both_directions(session, put):
    address = session.region(b"data")
    session.native.put_result = session.native.get_result = TimeoutError(
        "RPC timed out"
    )
    method = (
        session.store.batch_put_from_multi_buffers
        if put
        else session.store.batch_get_into_multi_buffers
    )
    with pytest.raises(TimeoutError):
        method(["k"], [[address]], [[4]])
    with pytest.raises(SessionUnavailable):
        session.store.batch_is_exist(["k"])
    assert session.store.state == "quarantined"
    assert session.allocator.freed == []


@pytest.mark.parametrize("put", [True, False])
@pytest.mark.parametrize("failure", ["raise", "nonzero"])
def test_submit_failure_drains_pending_copy_before_error_and_safe_close(
    session, put, failure
):
    submission_error = CopyFailure("submission exception")

    class DeferredCopier(LocalCopier):
        sync_calls = 0

        def submit(self, *args):
            if self.pending:
                if failure == "raise":
                    raise submission_error
                return 7
            self.pending.append(args)
            return 0

        def synchronize(self):
            self.sync_calls += 1
            assert len(self.pending) == 1
            for args in self.pending:
                assert super().submit(*args) == 0
            return super().synchronize()

    copier = DeferredCopier()
    session.store._copier_factory = lambda: copier
    address = session.region(b"ABCDEFGH" if put else b"XXXXXXXX")
    session.native.objects["k"] = b"ABCDEFGH"
    arena = session.store.write_arena if put else session.store.read_arena
    method = (
        session.store.batch_put_from_multi_buffers
        if put
        else session.store.batch_get_into_multi_buffers
    )
    with pytest.raises(CopyFailure) as error:
        method(["k"], [[address, address + 4]], [[4, 4]])
    if failure == "raise":
        assert error.value is submission_error
    else:
        assert str(error.value) == "copy submission returned nonzero"
    assert copier.sync_calls == 1 and not copier.pending
    assert ctypes.string_at(arena.base if put else address, 4) == b"ABCD"
    if not put:
        assert ctypes.string_at(address + 4, 4) == b"XXXX"
    assert len(session.native.get_calls) == int(not put)
    assert not session.native.put_calls
    assert session.store.state == "quarantined"
    assert session.store.reason == "copy submission failed"
    assert not session.store._copy_unsafe
    assert arena.leased and id(session.store) in _RETAINED
    with pytest.raises(SessionUnavailable):
        method(["new"], [[address]], [[4]])
    session.native.close_result = -901
    assert session.store.close() == -1
    assert session.allocator.freed == []
    session.native.close_result = 0
    assert session.store.close() == 0
    assert len(session.allocator.freed) == 2
    assert id(session.store) not in _RETAINED


@pytest.mark.parametrize("stage", ["submit", "sync", "raise"])
def test_copy_failure_never_releases_even_with_native_close_zero(session, stage):
    class FakeCopier(LocalCopier):
        def submit(self, *args):
            if stage == "raise":
                raise CopyFailure("submission exception")
            return 7 if stage == "submit" else super().submit(*args)

        def synchronize(self):
            if stage == "raise":
                raise CopyFailure("synchronization exception")
            return 7

    session.store._copier_factory = FakeCopier
    address = session.region(b"data")
    with pytest.raises(CopyFailure):
        session.store.batch_put_from_multi_buffers(["k"], [[address]], [[4]])
    assert not session.native.put_calls
    assert session.store._copy_unsafe
    assert session.store.close() == -1
    assert session.native.close_calls == 1
    assert session.store.close() == -1
    assert session.native.close_calls == 2
    assert session.store.state == "quarantined"
    assert session.store.write_arena.leased
    assert session.allocator.freed == []
    assert id(session.store) in _RETAINED


def test_cancel_after_native_get_does_not_scatter(session):
    address = session.region(b"XXXX")
    session.native.objects["k"] = b"data"
    session.native.hook = lambda _: session.store.cancel()
    with pytest.raises(SessionUnavailable):
        session.store.batch_get_into_multi_buffers(["k"], [[address]], [[4]])
    assert ctypes.string_at(address, 4) == b"XXXX"
    assert session.allocator.freed == []


@pytest.mark.parametrize("ack", [None, 1, -901, False, "0"])
def test_close_unacknowledged_retains_until_explicit_successful_retry(session, ack):
    session.native.close_result = ack
    assert session.store.close() == -1
    assert session.native.close_calls == 1
    assert session.store.state == "quarantined"
    assert not session.store._close_in_progress
    assert session.store.close() == -1
    assert session.native.close_calls == 2
    assert not session.allocator.freed
    assert id(session.store) in _RETAINED
    with pytest.raises(SessionUnavailable):
        session.store.batch_is_exist(["k"])
    session.native.close_result = 0
    assert session.store.state == "quarantined"
    assert session.native.close_calls == 2
    assert session.store.close() == 0
    assert session.native.close_calls == 3
    assert len(session.allocator.freed) == 2
    assert id(session.store) not in _RETAINED
    assert len(session.native.setup_calls) == 1


def test_normal_close_frees_after_ack_and_is_idempotent(session):
    assert session.store.close() == 0
    assert session.store.close() == 0
    assert session.native.close_calls == 1
    assert session.allocator.freed == [
        session.store.read_arena.base,
        session.store.write_arena.base,
    ]
    assert id(session.store) not in _RETAINED


def test_quarantined_rpc_can_release_only_after_safe_native_ack(session):
    session.store.cancel()
    assert not session.allocator.freed
    assert session.store.close() == 0
    assert len(session.allocator.freed) == 2


def test_gc_cannot_drop_unsafe_session():
    allocator, native = Allocator(), Native()
    native.close_result = -1
    store = StagedStore(
        native,
        allocator,
        DummyConfig("host:1", read_buffer_size=4, write_buffer_size=4),
    )
    reference, identity = weakref.ref(store), id(store)
    store.close()
    del store
    gc.collect()
    assert reference() is _RETAINED[identity]
    assert allocator.freed == []


def test_close_during_pending_rpc_never_frees_or_calls_native(session):
    entered, release = threading.Event(), threading.Event()
    errors = []
    session.native.hook = lambda _: (entered.set(), release.wait(5))
    address = session.region(b"data")

    def transfer():
        try:
            session.store.batch_put_from_multi_buffers(["k"], [[address]], [[4]])
        except Exception as error:
            errors.append(error)

    thread = threading.Thread(target=transfer)
    thread.start()
    assert entered.wait(2)
    assert session.store.close(timeout=0.01) == -1
    assert session.native.close_calls == 0 and session.allocator.freed == []
    release.set()
    thread.join(2)
    assert not thread.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], SessionUnavailable)
    assert session.store.state == "quarantined"
    assert session.store.write_arena.leased
    assert session.native.close_calls == 0 and session.allocator.freed == []
    with pytest.raises(SessionUnavailable):
        session.store.batch_is_exist(["k"])
    assert session.store.close() == 0
    assert session.native.close_calls == 1
    assert len(session.native.setup_calls) == 1
    assert len(session.allocator.freed) == 2


def test_parallel_read_write_use_independent_arenas_and_private_copiers(session):
    barrier = threading.Barrier(2)
    session.native.objects["get"] = b"read"
    session.native.hook = lambda _: barrier.wait(2)
    src, dst = session.region(b"data"), session.region(b"XXXX")
    errors = []

    def run(put):
        try:
            method = (
                session.store.batch_put_from_multi_buffers
                if put
                else session.store.batch_get_into_multi_buffers
            )
            method(["put" if put else "get"], [[src if put else dst]], [[4]])
        except Exception as error:
            errors.append(error)

    threads = [threading.Thread(target=run, args=(put,)) for put in (True, False)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(3)
        assert not thread.is_alive()
    assert errors == []
    assert len(session.store._copiers) == 2
    assert ctypes.string_at(dst, 4) == b"read"
    assert session.native.objects["put"] == b"data"


@pytest.mark.parametrize("reply", [[-901], [], [-900], [-800]])
def test_metadata_errors_do_not_quarantine_data_arenas(session, monkeypatch, reply):
    monkeypatch.setattr(session.native, "batch_is_exist", lambda keys: reply)
    with pytest.raises(ProtocolFailure):
        session.store.batch_is_exist(["a"])
    assert session.store.state == "open"
    address = session.region(b"data")
    assert session.store.batch_put_from_multi_buffers(["a"], [[address]], [[4]]) == [0]
    assert session.store.close() == 0


def test_reset_never_calls_native(session):
    with pytest.raises(NotImplementedError):
        session.store.remove_all(force=True)


def test_partial_registration_failure_retains_every_allocation_until_ack():
    class FailedRegistration(Native):
        def register_buffer(self, address, size):
            super().register_buffer(address, size)
            return -901 if len(self.registered) == 2 else 0

    allocator, native = Allocator(), FailedRegistration()
    native.close_result = -901
    with pytest.raises(RuntimeError, match="register full"):
        StagedStore(
            native,
            allocator,
            DummyConfig("host:1", read_buffer_size=8, write_buffer_size=8),
        )
    assert len(allocator.allocations) == 2
    assert allocator.freed == []
    assert native.close_calls == 1
    assert any(store._native is native for store in _RETAINED.values())


@pytest.mark.parametrize("supported", [False, True])
def test_setup_failure_requires_confirmed_capability_before_native_close(supported):
    class FailedSetup(Native):
        def setup_dummy(self, *args):
            self.setup_calls.append(args)
            self._safe_close_supported = supported
            return -901

    allocator, native = Allocator(), FailedSetup()
    with pytest.raises(RuntimeError, match="setup_dummy failed"):
        StagedStore(
            native,
            allocator,
            DummyConfig("host:1", read_buffer_size=8, write_buffer_size=8),
        )
    assert native.close_calls == int(supported)
    assert allocator.allocations == []
    assert any(store._native is native for store in _RETAINED.values()) is not supported


def test_native_close_exception_allows_only_explicit_retry(session, monkeypatch):
    native_close = session.native.close

    def close():
        session.native.close_calls += 1
        raise TimeoutError("close timeout")

    monkeypatch.setattr(session.native, "close", close)
    assert session.store.close() == -1
    assert session.native.close_calls == 1
    assert session.store.state == "quarantined"
    assert not session.store._close_in_progress
    assert session.store.close() == -1
    assert session.native.close_calls == 2
    assert session.allocator.freed == []
    monkeypatch.setattr(session.native, "close", native_close)
    assert session.native.close_calls == 2
    assert session.store.close() == 0
    assert session.native.close_calls == 3
    assert len(session.allocator.freed) == 2


def test_cancelled_rpc_is_uncertain_and_pins_entire_session(session):
    from concurrent.futures import CancelledError

    source = session.region(b"data")
    session.native.put_result = CancelledError()
    with pytest.raises(CancelledError):
        session.store.batch_put_from_multi_buffers(["k"], [[source]], [[4]])
    assert session.store.state == "quarantined"
    assert session.allocator.freed == []


def test_empty_batch_returns_without_native_and_deterministic_put_error_reusable(
    session,
):
    assert session.store.batch_put_from_multi_buffers([], [], []) == []
    assert session.native.put_calls == []
    address = session.region(b"data")
    session.native.put_result = [-200]
    assert session.store.batch_put_from_multi_buffers(["k"], [[address]], [[4]]) == [
        -200
    ]
    assert session.store.state == "open"
    assert not session.store.write_arena.leased


def test_arena_reserves_byte_spans_and_merges_free_neighbors():
    allocator = Allocator()
    arena = Arena(allocator, 32)
    stop = threading.Event()
    first = arena.reserve(8, stop)
    middle = arena.reserve(12, stop)
    last = arena.reserve(12, stop)
    assert (first, middle, last) == (0, 8, 20)
    assert arena.leased
    arena.release(first)
    arena.release(last)
    assert arena._free_spans == [(0, 8), (20, 12)]
    small = arena.reserve(4, stop)
    assert small == 0
    assert arena._free_spans == [(4, 4), (20, 12)]
    arena.release(middle)
    assert arena._free_spans == [(4, 28)]
    arena.release(small)
    assert not arena.leased
    assert arena._free_spans == [(0, 32)]
    assert arena.reserve(32, stop) == 0
    assert allocator.allocations == [(arena.base, 32)]
    assert allocator.freed == []
    arena.release(0)
    arena.release_after_safe_close()
    assert allocator.freed == [arena.base]


@pytest.mark.parametrize("mode", ["put", "get", "shared_get"])
def test_same_direction_concurrency_uses_independent_complete_batch_spans(
    session, mode
):
    put = mode == "put"
    barrier = threading.Barrier(4)
    payloads = [bytes([65 + index]) * 4 + bytes([97 + index]) * 4 for index in range(4)]
    keys = [[f"{index}-a", f"{index}-b"] for index in range(4)]
    if mode == "shared_get":
        keys = [["shared-a", "shared-b"] for _ in range(4)]
        payloads = [b"DATA1234"] * 4
    for names, data in zip(keys, payloads):
        if not put:
            session.native.objects.update(zip(names, (data[:4], data[4:])))
    local = [session.region(data if put else b"XXXXXXXX") for data in payloads]
    calls = session.native.put_calls if put else session.native.get_calls
    arena = session.store.write_arena if put else session.store.read_arena
    errors, results = [], [None] * 4

    def hook(direction):
        assert direction == ("put" if put else "get")
        barrier.wait(3)
        assert arena.leased
        for names, addresses, sizes, *_ in calls:
            for key, addrs, lengths in zip(names, addresses, sizes):
                assert (
                    ctypes.string_at(addrs[0], lengths[0])
                    == session.native.objects[key]
                )

    def run(index):
        try:
            method = (
                session.store.batch_put_from_multi_buffers
                if put
                else session.store.batch_get_into_multi_buffers
            )
            results[index] = method(
                keys[index], [[local[index]], [local[index] + 4]], [[4], [4]]
            )
        except Exception as error:
            errors.append(error)

    session.native.hook = hook
    threads = [threading.Thread(target=run, args=(index,)) for index in range(4)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(4)
        assert all(not thread.is_alive() for thread in threads)
        assert errors == []
    finally:
        barrier.abort()
        for thread in threads:
            thread.join(4)
    assert results == [[0, 0] if put else [4, 4]] * 4
    assert len(calls) == len(session.store._copiers) == 4
    assert sorted(call[1][0][0] - arena.base for call in calls) == [0, 8, 16, 24]
    for names, addresses, sizes, *_ in calls:
        assert len(names) == 2 and sizes == [[4], [4]]
        assert addresses[1][0] == addresses[0][0] + 4
    assert [ctypes.string_at(address, 8) for address in local] == payloads
    assert not arena.leased and arena._free_spans == [(0, 32)]
    assert len(session.allocator.allocations) == 2
    assert session.allocator.freed == []


@pytest.mark.parametrize("put", [True, False])
@pytest.mark.parametrize("stop_mode", [None, "close", "quarantine"])
def test_capacity_wait_is_released_or_stopped_without_reusing_pending_span(
    session, monkeypatch, put, stop_mode
):
    entered, release, waiting = threading.Event(), threading.Event(), threading.Event()
    arena = session.store.write_arena if put else session.store.read_arena
    calls = session.native.put_calls if put else session.native.get_calls
    method = (
        session.store.batch_put_from_multi_buffers
        if put
        else session.store.batch_get_into_multi_buffers
    )
    lengths = [24, 16] if stop_mode is None else [32, 8]
    payloads = [b"A" * lengths[0], b"B" * lengths[1]]
    local = [session.region(data if put else b"X" * len(data)) for data in payloads]
    session.native.objects.update(zip(("first", "second"), payloads))
    errors, results = {}, {}
    original_wait = arena.condition.wait

    def wait(timeout=None):
        waiting.set()
        return original_wait(timeout)

    def hook(_):
        entered.set()
        assert release.wait(5)

    def run(index):
        try:
            results[index] = method(
                ["first" if index == 0 else "second"],
                [[local[index]]],
                [[lengths[index]]],
            )
        except Exception as error:
            errors[index] = error

    monkeypatch.setattr(arena.condition, "wait", wait)
    session.native.hook = hook
    threads = [threading.Thread(target=run, args=(index,)) for index in range(2)]
    try:
        threads[0].start()
        assert entered.wait(2)
        threads[1].start()
        assert waiting.wait(2)
        assert len(calls) == 1
        assert arena._leases == {0: lengths[0]}
        if stop_mode is not None:
            if stop_mode == "close":
                assert session.store.close(timeout=0.05) == -1
            else:
                session.store.quarantine("test pending RPC")
            threads[1].join(2)
            assert not threads[1].is_alive()
            assert isinstance(errors[1], SessionUnavailable)
            assert threads[0].is_alive()
            assert session.store.state == "quarantined"
            assert arena.leased and arena._leases == {0: 32}
            assert arena._free_spans == []
            assert arena.reserve(8, session.store._stop) is None
            assert session.native.close_calls == 0
            assert session.allocator.freed == []
    finally:
        release.set()
        for thread in threads:
            if thread.ident is not None:
                thread.join(3)
    assert all(not thread.is_alive() for thread in threads)
    assert len(session.allocator.allocations) == 2
    if stop_mode is None:
        assert errors == {}
        assert results == {
            index: [0 if put else length] for index, length in enumerate(lengths)
        }
        assert len(calls) == 2
        assert calls[0][1][0][0] == calls[1][1][0][0] == arena.base
        assert [
            ctypes.string_at(address, length) for address, length in zip(local, lengths)
        ] == payloads
        assert not arena.leased and arena._free_spans == [(0, 32)]
    else:
        assert set(errors) == {0, 1}
        assert all(isinstance(error, SessionUnavailable) for error in errors.values())
        assert results == {} and len(calls) == 1
        assert arena._leases == {0: 32}
        with pytest.raises(SessionUnavailable):
            method(["second"], [[local[1]]], [[lengths[1]]])
        assert len(calls) == 1 and session.allocator.freed == []
        assert session.store.close() == 0
        assert session.native.close_calls == 1
        assert len(session.allocator.freed) == 2


@pytest.mark.parametrize("put", [True, False])
def test_uncertain_partial_span_is_pinned_even_with_spare_capacity(session, put):
    address = session.region(b"XXXXXXXX")
    session.native.objects["k"] = b"retained"
    session.native.put_result = session.native.get_result = [-901]
    arena = session.store.write_arena if put else session.store.read_arena
    method = (
        session.store.batch_put_from_multi_buffers
        if put
        else session.store.batch_get_into_multi_buffers
    )
    calls = session.native.put_calls if put else session.native.get_calls
    with pytest.raises(ProtocolFailure):
        method(["k"], [[address]], [[8]])
    assert arena._leases == {0: 8} and arena._free_spans == [(8, 24)]
    assert arena.reserve(8, session.store._stop) is None
    with pytest.raises(SessionUnavailable):
        method(["new"], [[address]], [[8]])
    assert len(calls) == 1 and arena.leased
    assert arena._leases == {0: 8}
    assert session.allocator.freed == []
    assert id(session.store) in _RETAINED
    if not put:
        assert ctypes.string_at(address, 8) == b"XXXXXXXX"
        assert ctypes.string_at(arena.base, 8) == b"retained"


@pytest.mark.parametrize("capability", ["missing", None, 0, 1, "true"])
def test_legacy_or_nonboolean_capability_never_calls_setup_or_close(capability):
    class LegacyNative(Native):
        @property
        def safe_close_supported(self):
            if capability == "missing":
                raise AttributeError("safe_close_supported")
            return capability

    allocator, native = Allocator(), LegacyNative()
    with pytest.raises(RuntimeError, match="safe_close_supported must be a boolean"):
        StagedStore(
            native,
            allocator,
            DummyConfig("host:1", read_buffer_size=8, write_buffer_size=8),
        )
    assert native.setup_calls == [] and native.close_calls == 0
    assert native.registered == [] and allocator.allocations == allocator.freed == []
    retained = next(store for store in _RETAINED.values() if store._native is native)
    assert retained.state == "quarantined"
    assert retained.close() == -1 and native.close_calls == 0


@pytest.mark.parametrize("capability", [False, None, 0, 1, "true", "missing"])
def test_unconfirmed_post_setup_capability_never_allocates_arenas(capability):
    class UnsupportedNative(Native):
        @property
        def safe_close_supported(self):
            if not self.setup_calls:
                return False
            if capability == "missing":
                raise AttributeError("safe_close_supported")
            return capability

    allocator, native = Allocator(), UnsupportedNative()
    with pytest.raises(RuntimeError, match="safe_close_supported must be True"):
        StagedStore(
            native,
            allocator,
            DummyConfig("host:1", read_buffer_size=8, write_buffer_size=8),
        )
    assert len(native.setup_calls) == 1
    assert native.close_calls == 0 and native.registered == []
    assert allocator.allocations == allocator.freed == []
    retained = next(store for store in _RETAINED.values() if store._native is native)
    assert retained.state == "quarantined"
    assert retained.read_arena is retained.write_arena is None
    assert retained.close() == -1 and native.close_calls == 0


def test_native_capability_is_readonly_boolean_and_activated_by_setup():
    native = Native()
    assert native.safe_close_supported is False
    with pytest.raises(AttributeError):
        native.safe_close_supported = True
    assert native.setup_dummy(0, 8, "host:1") == 0
    assert native.safe_close_supported is True


def test_concurrent_close_is_rejected_but_later_explicit_retry_can_ack(
    session, monkeypatch
):
    entered, release, completed = (
        threading.Event(),
        threading.Event(),
        threading.Event(),
    )
    results = []

    def close():
        session.native.close_calls += 1
        entered.set()
        assert release.wait(5)
        return 0 if completed.is_set() else -901

    monkeypatch.setattr(session.native, "close", close)
    thread = threading.Thread(target=lambda: results.append(session.store.close()))
    try:
        thread.start()
        assert entered.wait(2)
        assert session.store._close_in_progress
        assert session.store.close(timeout=0) == -1
        assert session.native.close_calls == 1
        assert session.allocator.freed == []
    finally:
        release.set()
        thread.join(3)
    assert not thread.is_alive() and results == [-1]
    assert session.store.state == "quarantined"
    assert not session.store._close_in_progress
    completed.set()
    assert session.native.close_calls == 1 and session.allocator.freed == []
    with pytest.raises(SessionUnavailable):
        session.store.batch_is_exist(["k"])
    assert session.store.close() == 0
    assert session.native.close_calls == 2
    assert len(session.allocator.freed) == 2
    assert len(session.native.setup_calls) == 1
