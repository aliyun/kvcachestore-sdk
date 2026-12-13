import importlib
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
BACKEND_MODULE = "mooncake_sglang_backend.backend"


class FakeNative:
    safe_close_supported = True

    def __init__(self):
        self.events = []
        self.register_result = 0
        self.close_result = 0
        self.backend = None

    def register_key_prefixes(self, prefixes):
        self.events.append(
            (
                "register",
                tuple(prefixes),
                self.backend.prefix_registered,
                self.backend.registered_key_prefix,
            )
        )
        if isinstance(self.register_result, Exception):
            raise self.register_result
        return self.register_result

    def close(self):
        self.events.append(("close",))
        if isinstance(self.close_result, Exception):
            raise self.close_result
        return self.close_result


def _isolated_module(name):
    return (
        name == "sglang"
        or name.startswith("sglang.")
        or (
            name == "mooncake_sglang_backend"
            or name.startswith("mooncake_sglang_backend.")
        )
    )


@pytest.fixture
def fake_sglang(monkeypatch):
    original = {
        name: mod for name, mod in sys.modules.items() if _isolated_module(name)
    }
    for name in original:
        del sys.modules[name]
    monkeypatch.syspath_prepend(str(PACKAGE_ROOT))

    class MooncakeStore:
        def __init__(self, storage_config=None, mem_pool=None):
            self.store = storage_config.native
            self.config = storage_config
            self.config_prefix = storage_config.prefix
            self.store.backend = self
            self.store.events.append(
                (
                    "parent_init",
                    self.prefix_registered,
                    self.registered_key_prefix,
                    mem_pool,
                )
            )
            if storage_config.failure_before is not None:
                raise storage_config.failure_before
            self.warmup()
            if storage_config.failure_after is not None:
                raise storage_config.failure_after

        def _tag_keys(self, keys):
            if self.config_prefix is None:
                return keys
            return [f"{self.config_prefix}_{key}" for key in keys]

        def warmup(self):
            self.store.events.append(
                ("parent_warmup", self.prefix_registered, self.registered_key_prefix)
            )
            if self.config.warmup_failure is not None:
                raise self.config.warmup_failure

    class StorageBackendFactory:
        _registry = {}
        calls = []

        @classmethod
        def register_backend(cls, name, module_path, class_name):
            cls.calls.append((name, module_path, class_name))
            cls._registry[name] = {
                "module_path": module_path,
                "class_name": class_name,
                "loader": lambda: getattr(
                    importlib.import_module(module_path), class_name
                ),
            }

    def make_config(**overrides):
        values = dict(
            native=FakeNative(),
            prefix="tenant_model",
            standalone_storage=True,
            failure_before=None,
            failure_after=None,
            warmup_failure=None,
        )
        values.update(overrides)
        return SimpleNamespace(**values)

    modules = (
        "sglang",
        "sglang.srt",
        "sglang.srt.mem_cache",
        "sglang.srt.mem_cache.storage",
        "sglang.srt.mem_cache.storage.mooncake_store",
        "sglang.srt.mem_cache.storage.mooncake_store.mooncake_store",
        "sglang.srt.mem_cache.storage.backend_factory",
    )
    try:
        for name in modules:
            module = ModuleType(name)
            module.__path__ = []
            sys.modules[name] = module
            parent, _, child = name.rpartition(".")
            if parent:
                setattr(sys.modules[parent], child, module)
        sys.modules[modules[-2]].MooncakeStore = MooncakeStore
        sys.modules[modules[-1]].StorageBackendFactory = StorageBackendFactory
        yield SimpleNamespace(
            parent=MooncakeStore,
            factory=StorageBackendFactory,
            config=make_config,
            backend_module=BACKEND_MODULE,
        )
    finally:
        for name in list(sys.modules):
            if _isolated_module(name):
                del sys.modules[name]
        sys.modules.update(original)


@pytest.fixture
def backend_class(fake_sglang):
    return importlib.import_module(
        fake_sglang.backend_module
    ).MooncakeKvcsHiCacheBackend
