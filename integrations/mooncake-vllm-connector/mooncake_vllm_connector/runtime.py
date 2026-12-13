# SPDX-License-Identifier: Apache-2.0
"""Local-only address registry and thread-private, checked copy runtime."""

import ctypes
import logging
import os
import threading
from dataclasses import dataclass
from typing import Any


class CopyFailure(RuntimeError):
    pass


@dataclass(frozen=True)
class Region:
    base: int
    size: int
    owner: Any
    device: Any = "cpu"

    def contains(self, address: int, size: int) -> bool:
        return self.base <= address and address + size <= self.base + self.size


class LocalRegions:
    """Retains tensor/storage owners. Nothing in this registry goes to native."""

    def __init__(self) -> None:
        self._regions: dict[int, Region] = {}
        self._lock = threading.Lock()

    def add(self, base: int, size: int, owner: Any, device: Any = "cpu") -> None:
        if type(base) is not int or type(size) is not int or base <= 0 or size <= 0:
            raise ValueError("invalid local memory region")
        region = Region(base, size, owner, device)
        with self._lock:
            old = self._regions.get(base)
            if old is not None and (old.size != size or str(old.device) != str(device)):
                raise ValueError("inconsistent views of the same local storage")
            self._regions[base] = region

    def resolve(self, address: int, size: int) -> Region:
        with self._lock:
            for region in self._regions.values():
                if region.contains(address, size):
                    return region
        raise ValueError(f"unowned local address {address:#x}, size {size}")


class LocalCopier:
    """Each instance belongs to one thread; no ctypes CUDA ABI calls.

    GPU byte views use public Tensor.set_/copy_ and torch.cuda.Stream APIs.
    Keep views alive through synchronization.
    """

    def __init__(self) -> None:
        self.thread_id = threading.get_ident()
        self.streams: dict[str, Any] = {}
        self.pending: list[Any] = []

    def submit(
        self,
        host_address: int,
        local_address: int,
        size: int,
        region: Region,
        put: bool,
    ) -> int:
        if threading.get_ident() != self.thread_id:
            raise CopyFailure("copier used by another thread")
        if size == 0:
            return 0
        if str(region.device) == "cpu":
            dst, src = (
                (host_address, local_address) if put else (local_address, host_address)
            )
            ctypes.memmove(dst, src, size)
            return 0
        if not str(region.device).startswith("cuda"):
            raise CopyFailure(f"unsupported local device {region.device}")
        import torch

        key = str(region.device)
        with torch.cuda.device(region.device):
            stream = self.streams.get(key)
            if stream is None:
                stream = self.streams[key] = torch.cuda.Stream(device=region.device)
            host_owner = (ctypes.c_ubyte * size).from_address(host_address)
            host_view = torch.frombuffer(host_owner, dtype=torch.uint8, count=size)
            storage = region.owner.untyped_storage()
            device_view = torch.empty(0, dtype=torch.uint8, device=region.device).set_(
                storage, local_address - storage.data_ptr(), (size,), (1,)
            )
            self.pending.extend((host_owner, host_view, device_view, region.owner))
            with torch.cuda.stream(stream):
                if put:
                    host_view.copy_(device_view, non_blocking=True)
                else:
                    device_view.copy_(host_view, non_blocking=True)
        return 0

    def synchronize(self) -> int:
        for stream in self.streams.values():
            try:
                stream.synchronize()
            except Exception as error:
                try:
                    logging.getLogger(__name__).error(
                        "GPU copy completion unproven; stopping worker: %s", error
                    )
                finally:
                    # Retaining a Tensor owner cannot prevent KV block ID reuse.
                    os._exit(1)
        self.pending.clear()
        return 0
