# SPDX-License-Identifier: Apache-2.0
import ctypes
import importlib
import sys
from types import SimpleNamespace

import pytest
from api_support import SOURCE, Cross, FakeTensor, Mamba, Spec, configs, execute
from conftest import Allocator, Native
from test_lookup import stock_lookup as _stock_lookup
from test_threads import request, wait_queue

from mooncake_vllm_connector.store import StagedStore

stock_lookup = _stock_lookup


def test_package_import_is_lightweight():
    package = importlib.import_module("mooncake_vllm_connector")
    assert package.__version__ == "0.2.0"


def test_api_load_hma_and_in_process_access_without_te(stock_api):
    cls = stock_api.connector.MooncakeDummyConnector
    assert cls.kv_cache_access(None) == stock_api.Access.IN_PROCESS
    assert stock_api.base.supports_hma(cls)
    assert cls.supports_sleep_mode(None) is False
    assert cls.supports_lookahead_block_hashes(None) is True
    assert "mooncake.engine" not in sys.modules


def test_scheduler_constructor_calls_only_v1base_and_stock_scheduler(
    stock_api, stock_lookup
):
    config, cache = configs()
    original = stock_api.connector.MooncakeStoreScheduler

    class Scheduler(original):
        def __init__(self, config, cache):
            super().__init__(config, cache)
            self.client = stock_lookup.new_stock(config)

    stock_api.monkeypatch.setattr(
        stock_api.connector, "MooncakeStoreScheduler", Scheduler
    )
    instance = stock_api.connector.MooncakeDummyConnector(
        config, stock_api.base.KVConnectorRole.SCHEDULER, cache
    )
    assert instance._vllm_config is config
    assert instance.connector_worker is None
    assert instance.connector_scheduler.config is config
    assert isinstance(
        instance.connector_scheduler.client, stock_lookup.lookup.LookupClient
    )
    assert len(stock_lookup.sockets) == len(stock_lookup.contexts) == 1
    assert instance.supports_reset_cache(None) is False
    assert instance.connector_scheduler.client.reset() is False
    instance.shutdown()
    instance.shutdown()
    assert stock_lookup.sockets[0].closed
    assert stock_lookup.contexts[0].closed
    with pytest.raises(NotImplementedError):
        instance.reset_cache()


@pytest.mark.parametrize("spec", [Cross(), Mamba()])
def test_hma_restrictions_are_stock_spec_based(stock_api, spec):
    if isinstance(spec, Mamba):
        spec.mamba_cache_mode = "all"
    config, cache = configs(spec=spec)
    with pytest.raises(ValueError):
        stock_api.connector.MooncakeDummyConnector(
            config, stock_api.base.KVConnectorRole.SCHEDULER, cache
        )


def test_worker_constructor_never_calls_stock_ctor_or_real_setup(stock_api):
    native, allocator = Native(), Allocator()
    fake_native = sys.modules["mooncake.store"]
    fake_native.MooncakeDistributedStore = lambda: native
    fake_native.MooncakeHostMemAllocator = lambda: allocator
    config, cache = configs({"read_buffer_size": 32, "write_buffer_size": 32})
    connector = stock_api.connector.MooncakeDummyConnector(
        config, stock_api.base.KVConnectorRole.WORKER, cache
    )
    worker = connector.connector_worker
    assert isinstance(worker.store, StagedStore)
    assert native.setup_calls == [(0, 16 * 1024**2, "host:50052")]
    expected_prefixes = sorted(
        {prefix + "@" for group in worker._lookup_key_prefixes for prefix in group}
    )
    assert native.prefix_calls == [expected_prefixes]
    assert len(native.registered) == 2
    assert worker.token_dbs[0].store_layout.metadata.cache_prefix == "test:dummy-0.2.0"
    assert type(worker.token_dbs[0]) is stock_api.data.ChunkedTokenDatabase
    assert (
        type(worker.token_dbs[0].store_layout) is stock_api.layout.RankLocalStoreLayout
    )
    assert worker.get_mem_pool_context() is None
    connector.shutdown()
    assert native.close_calls == 1 and len(allocator.freed) == 2


def test_worker_prefix_registration_failure_closes_before_serving(stock_api):
    native, allocator = Native(), Allocator()
    native.prefix_result = -900
    fake_native = sys.modules["mooncake.store"]
    fake_native.MooncakeDistributedStore = lambda: native
    fake_native.MooncakeHostMemAllocator = lambda: allocator
    config, cache = configs({"read_buffer_size": 32, "write_buffer_size": 32})
    with pytest.raises(RuntimeError, match="key prefix registration failed"):
        stock_api.connector.MooncakeDummyConnector(
            config, stock_api.base.KVConnectorRole.WORKER, cache
        )
    assert len(native.prefix_calls) == 1
    assert native.close_calls == 1
    assert len(allocator.freed) == 2
    assert native.put_calls == native.get_calls == []


def test_auto_namespace_reuses_stock_and_does_not_mutate_config(stock_api):
    config, _ = configs()
    before = dict(config.kv_transfer_config.kv_connector_extra_config)
    from mooncake_vllm_connector.config import DummyConfig

    prefix = stock_api.worker.resolve_cache_prefix(config, DummyConfig("host:1"))
    assert prefix.startswith("auto-")
    assert prefix.endswith(":dummy-0.2.0")
    assert config.kv_transfer_config.kv_connector_extra_config == before
    stock_api.env.VLLM_IMAGE_TAG = "local/vllm-openai:dev"
    stock_api.env.VLLM_BUILD_COMMIT = "unknown"
    with pytest.raises(ValueError):
        stock_api.worker.resolve_cache_prefix(config, DummyConfig("host:1"))


@pytest.mark.parametrize("device", ["cpu", "cuda:0"])
def test_registration_retains_local_gpu_ptrs_without_native_registration(
    stock_api, session, device
):
    config, cache = configs()
    monkeypatch = stock_api.monkeypatch
    monkeypatch.setattr(
        stock_api.worker.StagedStore, "create", lambda cfg: session.store
    )
    worker = stock_api.worker.MooncakeDummyWorker(config, cache)
    buffer = (ctypes.c_ubyte * 8)(*range(8))
    tensor = FakeTensor(buffer)
    tensor.device = device
    monkeypatch.setattr(worker, "_start_threads", lambda: None)
    before = list(session.native.registered)
    worker.register_kv_caches({"layer": tensor})
    address = ctypes.addressof(buffer)
    assert session.native.registered == before
    assert worker.store.regions.resolve(address, 8).owner is tensor
    if device.startswith("cuda"):
        assert worker._device_regions == {address: 8}
    db = worker.token_dbs[0]
    assert db.store_layout.kv_caches_base_addr == [address]
    assert db.store_layout.block_len == [4]
    assert db.store_layout.prepare_values([(0, 4), (4, 8)], [0, 1], [0, 0]) == (
        [[address], [address + 4]],
        [[4], [4]],
        [0, 1],
    )
    with pytest.raises(RuntimeError):
        worker.register_kv_caches({"layer": tensor})
    with pytest.raises(NotImplementedError):
        worker.unregister_kv_caches()
    worker.close()


def test_raw_stock_layout_includes_packed_scale_and_padding(stock_api, session):
    # A padded multi-block object includes bytes between blocks, not merely
    # a dtype-derived element count. Feed stock prepare_values to the facade.
    metadata = stock_api.layout.KeyMetadata(
        model_name="arbitrary", tp_rank=0, pcp_rank=0, dcp_rank=0, pp_rank=0
    )
    layout = stock_api.layout.RankLocalStoreLayout(metadata, 4, 4)
    address = session.region(bytes(range(24)))
    layout.set_kv_caches_base_addr([address])
    layout.block_stride = [8]
    layout.block_len = [6]
    addrs, sizes, _ = layout.prepare_values([(0, 8)], [0, 1], [0])
    assert sizes == [[14]]  # 6 data/scale bytes + 2 padding + 6 data/scale.
    assert session.store.batch_put_from_multi_buffers(["packed"], addrs, sizes) == [0]
    assert session.native.objects["packed"] == bytes(range(14))


def test_hisparse_local_registration_uses_stock_region_layout(stock_api, session):
    config, cache = configs()
    cache.hisparse_host_num_blocks = 2
    cache.kv_cache_groups[0].host_resident = True
    stock_api.monkeypatch.setattr(
        stock_api.worker.StagedStore, "create", lambda cfg: session.store
    )
    worker = stock_api.worker.MooncakeDummyWorker(config, cache)
    stock_api.monkeypatch.setattr(worker, "_start_threads", lambda: None)
    buffer = (ctypes.c_ubyte * 8)(*range(8))
    worker.register_kv_caches({"layer": FakeTensor(buffer)})
    assert worker.token_dbs[0].store_layout.block_stride == [4]
    assert len(session.native.registered) == 2
    worker.close()


def test_invalid_config_fails_before_any_native_allocation(stock_api):
    config, cache = configs({"load_async": False})
    with pytest.raises(ValueError):
        stock_api.connector.MooncakeDummyConnector(
            config, stock_api.base.KVConnectorRole.WORKER, cache
        )


def test_two_group_hma_registration_and_completion_type(stock_api, session):
    config, cache = configs()
    cache.kv_cache_groups.append(
        SimpleNamespace(
            kv_cache_spec=Spec(), layer_names=["layer2"], host_resident=False
        )
    )
    cache.prefix_cacheable_group_ids = [0, 1]
    stock_api.monkeypatch.setattr(
        stock_api.worker.StagedStore, "create", lambda cfg: session.store
    )
    connector = stock_api.connector.MooncakeDummyConnector(
        config, stock_api.base.KVConnectorRole.WORKER, cache
    )
    worker = connector.connector_worker
    assert worker._is_hma_required
    assert len(worker.token_dbs) == 2
    stock_api.monkeypatch.setattr(worker, "_start_threads", lambda: None)
    buffers = [(ctypes.c_ubyte * 8)(*range(8)) for _ in range(2)]
    worker.register_kv_caches(dict(zip(("layer", "layer2"), map(FakeTensor, buffers))))
    assert all(db.store_layout.block_len == [4] for db in worker.token_dbs)
    assert len(session.native.registered) == 2
    connector.shutdown()


@pytest.mark.parametrize("device", ["cpu", "cuda:0"])
@pytest.mark.parametrize("failure", [False, True])
def test_worker_wait_for_save_uses_registered_device_and_stock_job_protocol(
    stock_api, session, device, failure
):
    calls = []

    class Event:
        def __init__(self):
            calls.append("event")

        def record(self):
            calls.append("record")

        def synchronize(self):
            calls.append("synchronize")

    class Device:
        def __init__(self, selected):
            assert selected == device

        def __enter__(self):
            calls.append("device_enter")

        def __exit__(self, *args):
            calls.append("device_exit")

    class NoCuda:
        def __getattr__(self, name):
            pytest.fail(f"CPU cache accessed torch.cuda.{name}")

    monkeypatch = stock_api.monkeypatch
    cuda = NoCuda() if device == "cpu" else SimpleNamespace(Event=Event, device=Device)
    monkeypatch.setattr(
        stock_api.stock, "torch", SimpleNamespace(cuda=cuda), raising=False
    )
    config, cache = configs()
    config.model_config.model = "org/gpu-model" if device == "cpu" else "org/cpu-model"
    monkeypatch.setattr(stock_api.worker.StagedStore, "create", lambda _: session.store)
    connector = stock_api.connector.MooncakeDummyConnector(
        config, stock_api.base.KVConnectorRole.WORKER, cache
    )
    worker = connector.connector_worker
    worker.coord.store_mask = lambda *args, **kwargs: [[True, True]]
    buffer = (ctypes.c_ubyte * 8)(*range(8))
    tensor = FakeTensor(buffer)
    tensor.device = device
    if device != "cpu":

        def put(keys, addrs, sizes, config):
            calls.append("put")
            return [-901 if failure else 0] * len(keys)

        monkeypatch.setattr(session.store, "batch_put_from_multi_buffers", put)
    elif failure:
        session.native.put_result = [-901, -901]
    try:
        connector.register_kv_caches({"layer": tensor})
        saved = [request(), request()]
        saved[1].req_id, saved[1].store_job_id = "second", 20
        for item in saved:
            item.can_save = True
            item.current_event = object()
        skipped_event = object()
        skipped = SimpleNamespace(can_save=False, current_event=skipped_event)
        directory = SOURCE / "vllm/distributed/kv_transfer/kv_connector/v1"
        execute(directory / "base.py", ["KVConnectorMetadata"], stock_api.base, {})
        execute(
            directory / "mooncake/store/data.py",
            ["MooncakeStoreConnectorMetadata"],
            stock_api.data,
            {"KVConnectorMetadata": stock_api.base.KVConnectorMetadata},
        )
        metadata = stock_api.data.MooncakeStoreConnectorMetadata(set(), set())
        metadata.requests = [skipped, *saved]
        monkeypatch.setitem(
            connector.wait_for_save.__func__.__globals__,
            "MooncakeStoreConnectorMetadata",
            type(metadata),
        )
        connector.bind_connector_metadata(metadata)
        connector.wait_for_save()
        wait_queue(worker.kv_send_thread.request_queue)
        assert skipped.current_event is skipped_event
        assert worker.kv_send_thread.take_completed_saves() == {19: 1, 20: 1}
        assert worker.kv_send_thread.take_completed_saves() == {}
        assert worker.kv_send_thread.stored_requests == {"req": set(), "second": set()}
        if device == "cpu":
            assert calls == []
            assert all(item.current_event is None for item in saved)
            assert session.native.put_calls
        else:
            assert saved[0].current_event is saved[1].current_event
            assert isinstance(saved[0].current_event, Event)
            assert calls.count("event") == calls.count("record") == 1
            assert calls.count("synchronize") == 2
            assert (
                calls.index("record") < calls.index("synchronize") < calls.index("put")
            )
        before = list(calls)
        metadata.requests = [skipped]
        connector.wait_for_save()
        assert calls == before
    finally:
        connector.shutdown()
