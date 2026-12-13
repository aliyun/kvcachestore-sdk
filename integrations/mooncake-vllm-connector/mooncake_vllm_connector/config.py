# SPDX-License-Identifier: Apache-2.0
"""DummyClient configuration, independent of vLLM's native Store configuration."""

from dataclasses import dataclass
from typing import Any, Mapping

_MIB = 1024 * 1024


@dataclass(frozen=True)
class DummyConfig:
    real_client_address: str
    local_buffer_size: int = 16 * _MIB
    read_buffer_size: int = 128 * _MIB
    write_buffer_size: int = 128 * _MIB
    load_async: bool = True
    cache_prefix: str = "auto"

    def __post_init__(self) -> None:
        if not isinstance(self.real_client_address, str):
            raise ValueError("real_client_address must be a non-empty host:port")
        host, sep, port = self.real_client_address.strip().rpartition(":")
        if not sep or not host or not port.isdecimal() or not 0 < int(port) < 65536:
            raise ValueError("real_client_address must be a non-empty host:port")
        for name in ("local_buffer_size", "read_buffer_size", "write_buffer_size"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer in bytes")
        if self.load_async is not True:
            raise ValueError("only load_async=true is supported in version 0.1.0")
        if not isinstance(self.cache_prefix, str) or not self.cache_prefix:
            raise ValueError("cache_prefix must be a non-empty string")

    @classmethod
    def from_extra(cls, extra: Mapping[str, Any]) -> "DummyConfig":
        if extra.get("custom_mem_pool"):
            raise ValueError(
                "custom_mem_pool is unsupported; device memory stays local"
            )
        return cls(
            **{name: extra[name] for name in cls.__dataclass_fields__ if name in extra}
        )
