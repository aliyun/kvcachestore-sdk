# SPDX-License-Identifier: Apache-2.0
import ctypes
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from mooncake_vllm_connector import runtime
from mooncake_vllm_connector.runtime import CopyFailure, LocalCopier, Region


@pytest.fixture
def cuda_mock(monkeypatch):
    calls, streams = [], []

    class View:
        def __init__(self, address=0):
            self.address = address

        def set_(self, storage, offset, shape, stride):
            calls.append(("set", offset, shape, stride))
            self.address = storage.data_ptr() + offset
            return self

        def copy_(self, source, non_blocking):
            calls.append(("copy", non_blocking))
            ctypes.memmove(self.address, source.address, 4)
            return self

    class Stream:
        def __init__(self, device):
            self.device = device
            self.thread = threading.get_ident()
            self.fail = False
            streams.append(self)

        def synchronize(self):
            calls.append(("sync", self.device))
            if self.fail:
                raise CopyFailure("mock CUDA stream failed")

    @contextmanager
    def context(value):
        calls.append(("context", value))
        yield

    torch = SimpleNamespace(
        uint8="uint8",
        empty=lambda *a, **k: View(),
        frombuffer=lambda owner, **k: View(ctypes.addressof(owner)),
        cuda=SimpleNamespace(Stream=Stream, stream=context, device=context),
    )
    monkeypatch.setitem(sys.modules, "torch", torch)
    return SimpleNamespace(calls=calls, streams=streams)


def test_mock_gpu_public_byte_views_copy_exact_offset_and_private_stream(
    cuda_mock, session
):
    source = (ctypes.c_ubyte * 12)(*range(12))
    base = ctypes.addressof(source)
    owner = SimpleNamespace(
        untyped_storage=lambda: SimpleNamespace(data_ptr=lambda: base)
    )
    session.store.regions.add(base, 12, owner, "cuda:0")
    assert session.store.batch_put_from_multi_buffers(["gpu"], [[base + 4]], [[4]]) == [
        0
    ]
    assert session.native.objects["gpu"] == bytes(range(4, 8))
    session.native.objects["gpu"] = b"ABCD"
    assert session.store.batch_get_into_multi_buffers(["gpu"], [[base + 8]], [[4]]) == [
        4
    ]
    assert ctypes.string_at(base + 8, 4) == b"ABCD"
    assert len(cuda_mock.streams) == 1
    assert ("set", 4, (4,), (1,)) in cuda_mock.calls
    assert ("set", 8, (4,), (1,)) in cuda_mock.calls
    assert all(call[1] is True for call in cuda_mock.calls if call[0] == "copy")
    assert len([call for call in cuda_mock.calls if call[0] == "sync"]) == 2
    assert session.native.registered == session.allocator.allocations


def test_mock_gpu_sync_failure_exits_worker_and_keeps_owners(
    cuda_mock, session, monkeypatch, caplog
):
    class WorkerExit(BaseException):
        pass

    exits = []

    def exit_worker(code):
        exits.append(code)
        raise WorkerExit

    monkeypatch.setattr(runtime.os, "_exit", exit_worker)
    source = (ctypes.c_ubyte * 4)(1, 2, 3, 4)
    base = ctypes.addressof(source)
    owner = SimpleNamespace(
        untyped_storage=lambda: SimpleNamespace(data_ptr=lambda: base)
    )
    session.store.regions.add(base, 4, owner, "cuda:0")
    copier = LocalCopier()
    assert (
        copier.submit(
            session.store.write_arena.base,
            base,
            4,
            session.store.regions.resolve(base, 4),
            True,
        )
        == 0
    )
    cuda_mock.streams[0].fail = True
    session.store._copier_factory = lambda: copier
    with pytest.raises(WorkerExit):
        session.store.batch_put_from_multi_buffers(["gpu"], [[base]], [[4]])
    assert exits == [1]
    assert "mock CUDA stream failed" in caplog.text
    assert copier.pending and owner in copier.pending
    assert copier.streams["cuda:0"] is cuda_mock.streams[0]
    assert session.store._copy_unsafe
    assert not session.native.put_calls
    assert session.store.close() == -1
    assert session.allocator.freed == []


@pytest.mark.parametrize("logging_failure", [False, True])
def test_gpu_sync_failure_exits_subprocess_without_reporting_completion(
    logging_failure,
):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            f"""
import logging
import sys
from types import SimpleNamespace
sys.path.insert(0, {str(Path(runtime.__file__).resolve().parents[1])!r})
from mooncake_vllm_connector.runtime import LocalCopier

if {logging_failure!r}:
    def failed_log(*args, **kwargs):
        raise RuntimeError("logger failed")
    logging.getLogger("mooncake_vllm_connector.runtime").error = failed_log

def fail():
    print("sync-started", flush=True)
    raise RuntimeError("mock CUDA stream failed")

copier = LocalCopier()
copier.streams["cuda:0"] = SimpleNamespace(synchronize=fail)
try:
    copier.synchronize()
except Exception:
    print("completion-after-error", flush=True)
finally:
    print("completion-finally", flush=True)
print("completion-after-sync", flush=True)
""",
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert result.stdout == "sync-started\n"
    if not logging_failure:
        assert "mock CUDA stream failed" in result.stderr


def test_cpu_memmove_direction_and_byte_accuracy():
    src = (ctypes.c_ubyte * 256)(*range(256))
    dst = (ctypes.c_ubyte * 256)()
    copier = LocalCopier()
    region = Region(ctypes.addressof(src), 256, src)
    assert (
        copier.submit(ctypes.addressof(dst), ctypes.addressof(src), 256, region, True)
        == 0
    )
    assert copier.synchronize() == 0
    assert bytes(src) == bytes(dst)


def test_copier_cannot_cross_threads():
    copier = LocalCopier()
    failures = []

    def run():
        try:
            copier.submit(0, 0, 0, Region(0, 0, None), True)
        except CopyFailure as error:
            failures.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(2)
    assert len(failures) == 1


def test_unsupported_device_does_not_try_ctypes_gpu_abi(session):
    address = session.region(b"data", "xpu:0")
    with pytest.raises(CopyFailure):
        session.store.batch_put_from_multi_buffers(["xpu"], [[address]], [[4]])
    assert session.native.put_calls == []
    assert session.store.state == "quarantined"
