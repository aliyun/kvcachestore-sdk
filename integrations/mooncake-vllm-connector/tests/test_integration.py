# SPDX-License-Identifier: Apache-2.0
"""Opt-in only: uses an ALREADY running real client, never deploys one."""

import ctypes
import os
import sys
import uuid

import pytest

from mooncake_vllm_connector.config import DummyConfig
from mooncake_vllm_connector.store import StagedStore

ADDRESS = os.environ.get("MOONCAKE_DUMMY_TEST_ADDRESS")
pytestmark = pytest.mark.skipif(
    sys.platform != "linux" or not ADDRESS,
    reason="real native/GPU tests require Linux, native Mooncake and an existing "
    "MOONCAKE_DUMMY_TEST_ADDRESS; local environment has neither native nor GPU",
)


def test_real_native_cpu_roundtrip():
    pytest.importorskip("mooncake.store")
    store = StagedStore.create(
        DummyConfig(ADDRESS, read_buffer_size=4096, write_buffer_size=4096)
    )
    source = (ctypes.c_ubyte * 256)(*range(256))
    target = (ctypes.c_ubyte * 256)()
    src, dst = ctypes.addressof(source), ctypes.addressof(target)
    store.regions.add(src, 256, source)
    store.regions.add(dst, 256, target)
    key = "dummy-connector-test-" + uuid.uuid4().hex
    try:
        assert store.batch_put_from_multi_buffers([key], [[src]], [[256]]) == [0]
        assert store.batch_get_into_multi_buffers([key], [[dst]], [[256]]) == [256]
        assert bytes(target) == bytes(source)
    finally:
        assert store.close() == 0, "native safe-close acknowledgement is required"


def test_real_gpu_roundtrip():
    torch = pytest.importorskip("torch")
    pytest.importorskip("mooncake.store")
    if not torch.cuda.is_available():
        pytest.skip("real CUDA GPU unavailable")
    store = StagedStore.create(
        DummyConfig(ADDRESS, read_buffer_size=4096, write_buffer_size=4096)
    )
    source = torch.arange(256, dtype=torch.int64, device="cuda").to(torch.uint8)
    target = torch.zeros_like(source)
    torch.cuda.synchronize()
    for tensor in (source, target):
        storage = tensor.untyped_storage()
        store.regions.add(storage.data_ptr(), storage.nbytes(), tensor, tensor.device)
    key = "dummy-connector-gpu-test-" + uuid.uuid4().hex
    try:
        assert store.batch_put_from_multi_buffers(
            [key], [[source.data_ptr()]], [[256]]
        ) == [0]
        assert store.batch_get_into_multi_buffers(
            [key], [[target.data_ptr()]], [[256]]
        ) == [256]
        assert torch.equal(source, target)
    finally:
        assert store.close() == 0, "native safe-close acknowledgement is required"
