# SPDX-License-Identifier: Apache-2.0
"""Stock multi-buffer facade: only original registered SHM reaches DummyClient.

Native safety contract: close() must return integer 0 ONLY after all remote
access, reconnect/heartbeat activity and local mappings have safely stopped.
Any other return (including legacy None) retains the session indefinitely.
"""

import threading
import time
from contextlib import contextmanager
from typing import Any, Callable

from .arena import Arena, object_batches
from .config import DummyConfig
from .runtime import CopyFailure, LocalCopier, LocalRegions

_UNCERTAIN = {-800, -900, -901}  # TRANSFER_FAIL, RPC_FAIL, RPC_TIMEOUT
# Strong roots, not weakrefs: even a dropped connector must not free unsafe SHM.
_RETAINED: dict[int, "StagedStore"] = {}
_RETAINED_LOCK = threading.Lock()


class SessionUnavailable(RuntimeError):
    pass


class ProtocolFailure(RuntimeError):
    pass


class StagedStore:
    def __init__(
        self,
        native: Any,
        allocator: Any,
        config: DummyConfig,
        copier_factory: Callable[[], Any] = LocalCopier,
    ) -> None:
        self._native = native
        self._allocator = allocator
        self.config = config
        self.regions = LocalRegions()
        self._copier_factory = copier_factory
        self._copiers: dict[threading.Thread, Any] = {}
        self._condition = threading.Condition()
        self._state = "starting"
        self._active = 0
        self._stop = threading.Event()
        self._close_in_progress = False
        self._safe_close_supported = False
        self._copy_unsafe = False
        self.reason: str | None = None
        self.read_arena: Arena | None = None
        self.write_arena: Arena | None = None
        with _RETAINED_LOCK:
            _RETAINED[id(self)] = self
        try:
            if type(getattr(native, "safe_close_supported", None)) is not bool:
                raise RuntimeError("native safe_close_supported must be a boolean")
            # No real Store setup(), init_all(), or TransferEngine construction.
            result = native.setup_dummy(
                0, config.local_buffer_size, config.real_client_address.strip()
            )
            self._safe_close_supported = (
                getattr(native, "safe_close_supported", None) is True
            )
            if result != 0:
                raise RuntimeError("setup_dummy failed")
            if not self._safe_close_supported:
                raise RuntimeError(
                    "native safe_close_supported must be True after setup_dummy"
                )
            for name, size in (
                ("read_arena", config.read_buffer_size),
                ("write_arena", config.write_buffer_size),
            ):
                arena = Arena(allocator, size)
                setattr(self, name, arena)
                if native.register_buffer(arena.base, arena.size) != 0:
                    raise RuntimeError(f"register full {name} SHM failed")
            self._state = "open"
        except BaseException:
            self.quarantine("initialization failed")
            self.close()
            raise

    @classmethod
    def create(cls, config: DummyConfig) -> "StagedStore":
        from mooncake.store import MooncakeDistributedStore, MooncakeHostMemAllocator

        return cls(MooncakeDistributedStore(), MooncakeHostMemAllocator(), config)

    @property
    def state(self) -> str:
        with self._condition:
            return self._state

    def _check_open(self) -> None:
        if self._state != "open":
            raise SessionUnavailable(f"session {self._state}: {self.reason}")

    @contextmanager
    def _operation(self):
        with self._condition:
            self._check_open()
            self._active += 1
        try:
            yield
        finally:
            with self._condition:
                self._active -= 1
                self._condition.notify_all()

    def quarantine(self, reason: str, *, copy_unsafe: bool = False) -> None:
        with self._condition:
            if self._state != "closed":
                self._state = "quarantined"
                self.reason = self.reason or reason
                self._copy_unsafe |= copy_unsafe
                self._stop.set()
                self._condition.notify_all()
        self._wake_reservations()

    def _wake_reservations(self) -> None:
        for arena in (self.read_arena, self.write_arena):
            if arena is not None:
                arena.wake_waiters()

    def cancel(self) -> None:
        # An in-flight RPC cannot be proven cancelled. Never reuse its SHM.
        self.quarantine("cancelled")

    def _copier(self) -> Any:
        thread = threading.current_thread()
        with self._condition:
            copier = self._copiers.get(thread)
            if copier is None:
                copier = self._copiers[thread] = self._copier_factory()
            return copier

    def _copy(self, copier: Any, host: int, addr: int, size: int, put: bool) -> None:
        region = self.regions.resolve(addr, size)
        try:
            if copier.submit(host, addr, size, region, put) != 0:
                raise CopyFailure("copy submission returned nonzero")
        except BaseException:
            self._sync(copier)
            self.quarantine("copy submission failed")
            raise

    def _sync(self, copier: Any) -> None:
        try:
            if copier.synchronize() != 0:
                raise CopyFailure("copy synchronization returned nonzero")
        except BaseException:
            self.quarantine("copy synchronization failed", copy_unsafe=True)
            raise

    def _results(self, results: Any, totals: list[int], put: bool) -> list[int]:
        if not isinstance(results, (list, tuple)) or len(results) != len(totals):
            raise ProtocolFailure("native result count does not match object count")
        values = list(results)
        for result, total in zip(values, totals):
            if type(result) is not int:
                raise ProtocolFailure("native result must be an integer")
            if result in _UNCERTAIN:
                raise ProtocolFailure(f"uncertain native operation: {result}")
            if result >= 0 and result != (0 if put else total):
                raise ProtocolFailure(
                    f"invalid {'PUT' if put else 'GET'} length {result}"
                )
        return values

    def _transfer(self, keys, addresses, sizes, put, config=None) -> list[int]:
        if not (len(keys) == len(addresses) == len(sizes)):
            raise ValueError("keys, addresses and sizes must have equal counts")
        totals: list[int] = []
        # Validate the entire plan before touching any buffers or submitting RPCs.
        for addrs, lengths in zip(addresses, sizes):
            if len(addrs) != len(lengths) or not addrs:
                raise ValueError("every object must have aligned, nonempty segments")
            for addr, length in zip(addrs, lengths):
                if (
                    type(addr) is not int
                    or addr <= 0
                    or type(length) is not int
                    or length < 0
                ):
                    raise ValueError("invalid local segment")
                self.regions.resolve(addr, length)
            totals.append(sum(lengths))
        arena = self.write_arena if put else self.read_arena
        if arena is None:
            raise SessionUnavailable("arena not initialized")
        batches = object_batches(totals, arena.size)
        results: list[int] = []
        with self._operation():
            copier = self._copier()
            for start, end in batches:
                reservation = arena.reserve(sum(totals[start:end]), self._stop)
                if reservation is None:
                    raise SessionUnavailable("session stopped while reserving SHM")
                with self._condition:
                    self._check_open()
                host_base = arena.base + reservation
                offsets, offset = [], 0
                for index in range(start, end):
                    offsets.append(offset)
                    if put:
                        for addr, length in zip(addresses[index], sizes[index]):
                            self._copy(copier, host_base + offset, addr, length, True)
                            offset += length
                    else:
                        offset += totals[index]
                if put:
                    self._sync(copier)
                # One contiguous SHM span per complete stock object, no GPU ptrs.
                host_addrs = [[host_base + offset] for offset in offsets]
                host_sizes = [[total] for total in totals[start:end]]
                with self._condition:
                    self._check_open()
                try:
                    if put:
                        args = (keys[start:end], host_addrs, host_sizes)
                        raw = self._native.batch_put_from_multi_buffers(
                            *args, *(() if config is None else (config,))
                        )
                    else:
                        raw = self._native.batch_get_into_multi_buffers(
                            keys[start:end], host_addrs, host_sizes
                        )
                    batch_results = self._results(raw, totals[start:end], put)
                except BaseException:
                    self.quarantine("native transfer outcome uncertain")
                    raise
                with self._condition:
                    self._check_open()
                if not put:
                    for index, result, offset in zip(
                        range(start, end), batch_results, offsets
                    ):
                        if result < 0:
                            continue  # Deterministic miss/error: never copy data.
                        for addr, length in zip(addresses[index], sizes[index]):
                            self._copy(copier, host_base + offset, addr, length, False)
                            offset += length
                    self._sync(copier)
                with self._condition:
                    self._check_open()
                    results.extend(batch_results)
                    arena.release(reservation)
        return results

    def batch_put_from_multi_buffers(self, keys, addresses, sizes, config=None):
        return self._transfer(keys, addresses, sizes, True, config)

    def batch_get_into_multi_buffers(self, keys, addresses, sizes):
        return self._transfer(keys, addresses, sizes, False)

    def _metadata(self, name: str, keys):
        with self._operation():
            result = getattr(self._native, name)(keys)
            if not isinstance(result, (list, tuple)) or len(result) != len(keys):
                raise ProtocolFailure("metadata result count mismatch")

            def uncertain(value):
                if isinstance(value, (tuple, list)):
                    return any(uncertain(item) for item in value)
                return type(value) is int and value in _UNCERTAIN

            # Lookup RPCs cannot access the data arenas; report errors upstream.
            if any(uncertain(value) for value in result):
                raise ProtocolFailure("uncertain metadata RPC")
            with self._condition:
                self._check_open()
            return result

    def register_key_prefixes(self, prefixes: list[str]) -> None:
        with self._operation():
            result = self._native.register_key_prefixes(prefixes)
            if type(result) is not int or result != 0:
                raise ProtocolFailure(f"key prefix registration failed: {result!r}")
            with self._condition:
                self._check_open()

    def batch_is_exist(self, keys):
        return self._metadata("batch_is_exist", keys)

    def batch_get_replica_desc(self, keys):
        return self._metadata("batch_get_replica_desc", keys)

    def __getattr__(self, name):
        # Selective lease uses hasattr to detect the optional probe capability.
        if name == "batch_probe_key" and hasattr(self._native, name):
            return lambda keys: self._metadata(name, keys)
        raise AttributeError(name)

    def remove_all(self, *args, **kwargs):
        raise NotImplementedError("shared DummyClient store reset is unsupported")

    def close(self, timeout: float = 5.0) -> int:
        deadline = time.monotonic() + timeout
        with self._condition:
            if self._state == "closed":
                return 0
            if self._close_in_progress:
                return -1
            self._close_in_progress = True
            self._state = "closing"
            self._stop.set()
        try:
            self._wake_reservations()
            with self._condition:
                while self._active:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._condition.wait(remaining)
                timed_out = bool(self._active)
            if timed_out:
                self.quarantine("close timed out with active operations")
                return -1
            if not self._safe_close_supported:
                self.quarantine("native safe close capability unconfirmed")
                return -1
            result = self._native.close()
            if type(result) is not int or result != 0:
                self.quarantine(f"native safe close not acknowledged: {result!r}")
                return -1
            if self._copy_unsafe:
                # Native quiescence does not establish CUDA quiescence.
                self.quarantine("copy completion unproven; retain local and SHM owners")
                return -1
            for arena in (self.read_arena, self.write_arena):
                if arena is not None:
                    arena.release_after_safe_close()
            with self._condition:
                self._state = "closed"
            with _RETAINED_LOCK:
                _RETAINED.pop(id(self), None)
            return 0
        except BaseException:
            self.quarantine("safe close/free failed")
            return -1
        finally:
            with self._condition:
                self._close_in_progress = False
                self._condition.notify_all()
