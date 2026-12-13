# SPDX-License-Identifier: Apache-2.0
import importlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from api_support import SOURCE, configs, execute


@pytest.fixture
def stock_lookup(stock_api):
    lookup = importlib.import_module("mooncake_vllm_connector.lookup")
    directory = SOURCE / "vllm/distributed/kv_transfer/kv_connector"
    stock = stock_api.stock
    execute(directory / "utils.py", ["CircuitBreaker"], stock, {})
    execute(
        directory / "v1/mooncake/store/data.py",
        ["TailKeyBoundary", "MooncakeLookupResult"],
        stock,
        {},
    )
    execute(
        directory / "v1/mooncake/store/protocol.py",
        ["decode_lookup_response"],
        stock,
        {"TAIL_KEY_BOUNDARY_ENTRY_SIZE": 8},
    )
    execute(
        directory / "v1/mooncake/store/worker.py",
        ["LookupState", "_lookup_signature", "LookupKeyClient"],
        stock,
        {
            "ThreadPoolExecutor": ThreadPoolExecutor,
            "LOOKUP_BREAKER_COOLDOWN_S": 30,
            "LOOKUP_BREAKER_FAILURE_THRESHOLD": 3,
            "LOOKUP_MSG": b"lookup",
            "zmq": lookup.zmq,
        },
    )
    release, started = threading.Event(), threading.Event()
    release.set()
    calls, sockets, clients, contexts = [], [], [], []

    class Socket:
        def __init__(self):
            self.active = False
            self.closed = False
            self.frames = []
            self.owner = None

        def setsockopt(self, *args):
            pass

        def poll(self, timeout, event):
            if event == lookup.zmq.POLLOUT:
                return True
            if release.wait(timeout / 1000):
                return True
            self.active = False
            calls.append(("timeout", threading.get_ident()))
            return False

        def send_multipart(self, frames, **kwargs):
            assert not self.closed
            self.owner = threading.get_ident()
            self.frames.append(frames)
            self.active = True
            calls.append(("send", self.owner))
            started.set()

        def recv(self, **kwargs):
            assert not self.closed
            self.active = False
            calls.append(("recv", threading.get_ident()))
            return (8).to_bytes(4, "big")

        def close(self, linger):
            assert not self.active, "socket closed during active RPC"
            assert not self.closed, "socket closed twice"
            self.closed = True
            calls.append(("socket_close", threading.get_ident()))

    class Context:
        def __init__(self):
            contexts.append(self)
            self.closed = False

        def term(self):
            assert not self.closed
            self.closed = True
            calls.append(("context_term", threading.get_ident()))

    def make_socket(*args, **kwargs):
        sock = Socket()
        sockets.append(sock)
        return sock

    monkeypatch = stock_api.monkeypatch
    for name, value in {
        "REQ": 3,
        "REQ_RELAXED": 53,
        "REQ_CORRELATE": 52,
        "POLLOUT": 2,
        "POLLIN": 1,
        "NOBLOCK": 1,
        "Context": Context,
    }.items():
        monkeypatch.setattr(lookup.zmq, name, value, raising=False)
    monkeypatch.setattr(stock, "make_zmq_socket", make_socket, raising=False)
    monkeypatch.setattr(
        stock,
        "get_zmq_rpc_path_lookup",
        lambda _: "ipc://lookup-fixture",
        raising=False,
    )

    def new_stock(config=None):
        config = config or configs({"lookup_prefetch_limit": 2})[0]
        client = stock.LookupKeyClient(config)
        clients.append(client)
        return client

    def new_client():
        return lookup.LookupClient(new_stock())

    yield SimpleNamespace(
        lookup=lookup,
        new_client=new_client,
        new_stock=new_stock,
        release=release,
        started=started,
        calls=calls,
        sockets=sockets,
        contexts=contexts,
        stock=stock,
    )
    release.set()
    for client in clients:
        if isinstance(client.executor, lookup.LookupClient):
            client.executor.close()
        else:
            client.executor.submit(lambda: client.socket.close(linger=0)).result()
            client.executor.submit(client.ctx.term).result()
            client.executor.shutdown(wait=True)


def test_lookup_wire_protocol_reset_rejected_and_owner_thread_shutdown(stock_api):
    lookup = importlib.import_module("mooncake_vllm_connector.lookup")
    ready, replied = threading.Event(), threading.Event()
    messages, results, calls = [], [], []

    class Socket:
        def poll(self, timeout):
            ready.wait(timeout / 1000)
            return bool(messages)

        def recv_multipart(self, copy):
            frame = messages.pop(0)
            ready.clear()
            return frame

        def send(self, payload):
            results.append(payload)
            replied.set()

        def close(self, linger):
            calls.append(("socket_close", threading.get_ident()))

    class Context:
        def term(self):
            calls.append(("context_term", threading.get_ident()))

    stock_api.monkeypatch.setattr(lookup.zmq, "Context", Context, raising=False)
    stock_api.monkeypatch.setattr(
        stock_api.stock, "make_zmq_socket", lambda *a, **k: Socket(), raising=False
    )
    path = str(Path(__file__).resolve().parent / "never-created-lookup-socket")
    stock_api.monkeypatch.setattr(
        stock_api.stock,
        "get_zmq_rpc_path_lookup",
        lambda config: "ipc://" + path,
        raising=False,
    )
    stock_api.monkeypatch.setattr(
        stock_api.stock,
        "BlobBlockHashes",
        lambda blob, length: (bytes(blob), length),
        raising=False,
    )
    worker = SimpleNamespace(
        lookup=lambda n, hashes: calls.append(("lookup", n, hashes))
    )
    server = lookup.LookupServer(worker, SimpleNamespace())

    def submit(frames):
        replied.clear()
        messages.append(frames)
        ready.set()
        assert replied.wait(2)

    submit(
        [
            b"lookup",
            (8).to_bytes(4, "big"),
            (4).to_bytes(4, "big"),
            SimpleNamespace(buffer=memoryview(b"abcdefgh")),
        ]
    )
    assert results == [b"response"]
    assert ("lookup", 8, (b"abcdefgh", 4)) in calls
    submit([b"reset"])
    assert results[-1] == b"error"
    assert server.close(timeout=2)
    assert not server.thread.is_alive()
    assert ("socket_close", server.thread.ident) in calls
    assert ("context_term", server.thread.ident) in calls
    assert not Path(path).exists()


def test_lookup_startup_failure_is_reported(stock_api):
    lookup = importlib.import_module("mooncake_vllm_connector.lookup")
    stock_api.monkeypatch.setattr(
        lookup.zmq,
        "Context",
        lambda: (_ for _ in ()).throw(RuntimeError("ZMQ unavailable")),
        raising=False,
    )
    stock_api.monkeypatch.setattr(
        stock_api.stock,
        "get_zmq_rpc_path_lookup",
        lambda config: (
            "ipc://"
            + str(Path(__file__).resolve().parent / "never-created-lookup-socket")
        ),
        raising=False,
    )
    with pytest.raises(RuntimeError, match="lookup startup failed"):
        lookup.LookupServer(SimpleNamespace(), SimpleNamespace())


def test_lookup_client_adopts_stock_socket_protocol_and_prefetch(stock_lookup):
    api = stock_lookup
    client = api.new_client()
    original = client._client
    assert isinstance(client._executor, ThreadPoolExecutor)
    assert original.executor is client
    assert len(api.sockets) == len(api.contexts) == 1
    assert client.prefetch("req", 8, [b"aaaa", b"bbbb"])
    result = client.lookup("req", 8, [b"aaaa", b"bbbb"])
    assert result.hit_length == 8
    assert api.sockets[0].frames == [
        (b"lookup", b"\x00\x00\x00\x08", b"\x00\x04", b"aaaabbbb")
    ]
    assert original._lookups == {}
    assert client.reset() is False
    client.close()
    client.close()
    assert client.lookup("closed", 8, [b"cccc"], non_block=True).hit_length == 0
    assert client.prefetch("closed", 8, [b"cccc"]) is False
    assert [name for name, _ in api.calls].count("socket_close") == 1
    assert [name for name, _ in api.calls].count("context_term") == 1
    owner = api.sockets[0].owner
    assert owner != threading.get_ident()
    assert ("socket_close", owner) in api.calls
    assert ("context_term", owner) in api.calls
    assert all(not thread.is_alive() for thread in client._executor._threads)


@pytest.mark.parametrize("deadline", [False, True])
@pytest.mark.parametrize("non_block", [False, True])
def test_lookup_close_drains_active_rpc_cancels_pending_on_owner(
    stock_lookup, deadline, non_block
):
    api = stock_lookup
    api.release.clear()
    client = api.new_client()
    result, errors = [], []

    def run_lookup():
        try:
            result.append(client.lookup("active", 8, [b"aaaa"], non_block=non_block))
        except BaseException as exc:
            errors.append(exc)

    lookup_thread = threading.Thread(target=run_lookup)
    lookup_thread.start()
    assert api.started.wait(2)
    assert client.prefetch("pending", 8, [b"bbbb"])
    pending = client._client._lookups["pending"].future
    cancelled = threading.Event()
    pending.add_done_callback(lambda _: cancelled.set())
    client.discard("active")
    closers = [threading.Thread(target=client.close) for _ in range(2)]
    start = time.monotonic()
    closers[0].start()
    assert cancelled.wait(2)
    assert pending.cancelled()
    closers[1].start()
    assert api.sockets[0].closed is False
    assert api.contexts[0].closed is False
    assert closers[0].is_alive() and closers[1].is_alive()
    assert client.lookup("new", 8, [b"cccc"]).hit_length == 0
    assert client.prefetch("new", 8, [b"cccc"]) is False
    if not deadline:
        api.release.set()
    for thread in [lookup_thread, *closers]:
        thread.join(2)
        assert not thread.is_alive()
    assert errors == []
    assert len(api.sockets[0].frames) == 1
    names = [name for name, _ in api.calls]
    outcome = "timeout" if deadline else "recv"
    assert names.index(outcome) < names.index("socket_close")
    assert time.monotonic() - start < 2
    owner = api.sockets[0].owner
    assert ("socket_close", owner) in api.calls
    assert ("context_term", owner) in api.calls
    client.close()
    assert names.count("socket_close") == 1
    if not non_block:
        assert result[0].hit_length == (0 if deadline else 8)
    assert client._futures == set()
    assert client._client._prefetch_slots.acquire(blocking=False)
    assert client._client._prefetch_slots.acquire(blocking=False)
    assert all(not thread.is_alive() for thread in client._executor._threads)


@pytest.mark.parametrize("method", ["lookup", "prefetch"])
def test_lookup_submission_racing_close_returns_miss_without_runtime_error(
    stock_lookup, stock_api, method
):
    api = stock_lookup
    client = api.new_client()
    entered, resume = threading.Event(), threading.Event()
    original = getattr(client._client, method)

    def delayed(*args, **kwargs):
        entered.set()
        assert resume.wait(2)
        return original(*args, **kwargs)

    stock_api.monkeypatch.setattr(client._client, method, delayed)
    results, errors = [], []

    def call():
        try:
            results.append(getattr(client, method)("req", 8, [b"aaaa"]))
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=call)
    thread.start()
    assert entered.wait(2)
    client.close()
    resume.set()
    thread.join(2)
    assert not thread.is_alive()
    assert errors == []
    if method == "lookup":
        assert results[0].hit_length == 0
    else:
        assert results == [False]
        assert client._client._prefetch_slots.acquire(blocking=False)
        assert client._client._prefetch_slots.acquire(blocking=False)
    assert api.sockets[0].frames == []
