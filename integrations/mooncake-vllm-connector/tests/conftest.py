# SPDX-License-Identifier: Apache-2.0
import ctypes
from types import SimpleNamespace

import pytest

from mooncake_vllm_connector.config import DummyConfig
from mooncake_vllm_connector.store import StagedStore

pytest_plugins = ("api_support",)


class Allocator:
    def __init__(self):
        self.buffers = {}
        self.allocations = []
        self.freed = []

    def alloc(self, size):
        buffer = (ctypes.c_ubyte * size)()
        address = ctypes.addressof(buffer)
        self.buffers[address] = buffer
        self.allocations.append((address, size))
        return address

    def free(self, address):
        self.freed.append(address)
        del self.buffers[address]
        return 0


class Native:
    def __init__(self):
        self.registered = []
        self.setup_calls = []
        self.prefix_calls = []
        self.prefix_result = 0
        self.put_calls = []
        self.get_calls = []
        self.objects = {}
        self.close_calls = 0
        self.close_result = 0
        self.put_result = None
        self.get_result = None
        self.hook = None
        self._safe_close_supported = False

    @property
    def safe_close_supported(self):
        return self._safe_close_supported

    def setup_dummy(self, *args):
        self.setup_calls.append(args)
        self._safe_close_supported = True
        return 0

    def setup(self, *args):
        raise AssertionError("must never create real TE")

    def register_buffer(self, address, size):
        self.registered.append((address, size))
        return 0

    def register_key_prefixes(self, prefixes):
        self.prefix_calls.append(list(prefixes))
        return self.prefix_result

    def _check(self, addresses, sizes):
        for addrs, lengths in zip(addresses, sizes, strict=True):
            assert len(addrs) == len(lengths) == 1
            for address, length in zip(addrs, lengths, strict=True):
                assert any(
                    base <= address and address + length <= base + size
                    for base, size in self.registered
                )

    def batch_put_from_multi_buffers(self, keys, addresses, sizes, config=None):
        self._check(addresses, sizes)
        self.put_calls.append((list(keys), addresses, sizes, config))
        for key, addrs, lengths in zip(keys, addresses, sizes, strict=True):
            self.objects[key] = b"".join(
                ctypes.string_at(a, n) for a, n in zip(addrs, lengths)
            )
        if self.hook:
            self.hook("put")
        if isinstance(self.put_result, BaseException):
            raise self.put_result
        return self.put_result if self.put_result is not None else [0] * len(keys)

    def batch_get_into_multi_buffers(self, keys, addresses, sizes):
        self._check(addresses, sizes)
        self.get_calls.append((list(keys), addresses, sizes))
        result = []
        for key, addrs, lengths in zip(keys, addresses, sizes, strict=True):
            data = self.objects.get(key)
            if data is None:
                result.append(-500)
                continue
            ctypes.memmove(addrs[0], data, min(len(data), lengths[0]))
            result.append(len(data))
        if self.hook:
            self.hook("get")
        if isinstance(self.get_result, BaseException):
            raise self.get_result
        return self.get_result if self.get_result is not None else result

    def batch_is_exist(self, keys):
        return [int(key in self.objects) for key in keys]

    def close(self):
        self.close_calls += 1
        return self.close_result


@pytest.fixture
def session():
    allocator, native = Allocator(), Native()
    config = DummyConfig(
        "127.0.0.1:50052",
        read_buffer_size=32,
        write_buffer_size=32,
        cache_prefix="test",
    )
    store = StagedStore(native, allocator, config)
    result = SimpleNamespace(store=store, allocator=allocator, native=native, owners=[])

    def region(data, device="cpu"):
        buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        address = ctypes.addressof(buffer)
        result.owners.append(buffer)
        store.regions.add(address, len(data), buffer, device)
        return address

    result.region = region
    yield result
    store.close()
