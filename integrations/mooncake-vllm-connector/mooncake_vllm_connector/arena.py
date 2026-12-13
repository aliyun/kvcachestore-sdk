# SPDX-License-Identifier: Apache-2.0
"""One preallocated, fully registered original SHM region per direction."""

import threading
from typing import Any


class Arena:
    def __init__(self, allocator: Any, size: int) -> None:
        self.allocator = allocator
        self.size = size
        self.condition = threading.Condition()
        self.base = int(allocator.alloc(size))
        if self.base <= 0:
            raise MemoryError("MooncakeHostMemAllocator.alloc returned a null address")
        self.freed = False
        self._free_spans = [(0, size)]
        self._leases: dict[int, int] = {}

    @property
    def leased(self) -> bool:
        with self.condition:
            return bool(self._leases)

    def reserve(self, size: int, stop: threading.Event) -> int | None:
        if size <= 0 or size > self.size:
            raise ValueError("reservation must fit the arena")
        with self.condition:
            while not stop.is_set() and not self.freed:
                for index, (offset, available) in enumerate(self._free_spans):
                    if available < size:
                        continue
                    if available == size:
                        del self._free_spans[index]
                    else:
                        self._free_spans[index] = (offset + size, available - size)
                    self._leases[offset] = size
                    return offset
                self.condition.wait()
        return None

    def release(self, offset: int) -> None:
        with self.condition:
            size = self._leases.pop(offset)
            spans = sorted([*self._free_spans, (offset, size)])
            merged: list[tuple[int, int]] = []
            for start, length in spans:
                if merged and merged[-1][0] + merged[-1][1] == start:
                    previous, available = merged[-1]
                    merged[-1] = (previous, available + length)
                else:
                    merged.append((start, length))
            self._free_spans = merged
            self.condition.notify_all()

    def wake_waiters(self) -> None:
        with self.condition:
            self.condition.notify_all()

    def release_after_safe_close(self) -> None:
        # Only the session owns this operation. No per-request free/unregister.
        with self.condition:
            if not self.freed:
                result = self.allocator.free(self.base)
                if result is not None and result != 0:
                    raise RuntimeError(f"SHM free failed: {result}")
                self.freed = True
                self._leases.clear()
                self._free_spans.clear()
                self.condition.notify_all()


def object_batches(totals: list[int], capacity: int) -> list[tuple[int, int]]:
    """Never split an object, including packed data, scales and padding."""
    batches: list[tuple[int, int]] = []
    start = 0
    used = 0
    for index, total in enumerate(totals):
        if total <= 0 or total > capacity:
            raise ValueError(f"object {index} size {total} exceeds arena {capacity}")
        if used + total > capacity:
            batches.append((start, index))
            start, used = index, 0
        used += total
    if start < len(totals):
        batches.append((start, len(totals)))
    return batches
