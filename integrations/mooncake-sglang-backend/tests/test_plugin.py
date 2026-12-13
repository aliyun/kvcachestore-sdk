import importlib
import importlib.abc
import sys
from pathlib import Path

import pytest

try:
    import tomllib
except ModuleNotFoundError:
    import tomli as tomllib


class RejectEagerBackendImport(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "mooncake_sglang_backend.backend" or fullname == "torch":
            raise AssertionError(f"Unexpected eager import: {fullname}")
        return None


def test_plugin_import_and_registration_are_lazy(fake_sglang, monkeypatch):
    monkeypatch.setattr(sys, "meta_path", [RejectEagerBackendImport(), *sys.meta_path])
    plugin = importlib.import_module("mooncake_sglang_backend.plugin")
    assert fake_sglang.factory.calls == []
    assert fake_sglang.backend_module not in sys.modules

    plugin.register()

    assert fake_sglang.factory.calls == [
        ("mooncake", "mooncake_sglang_backend.backend", "MooncakeKvcsHiCacheBackend")
    ]
    assert fake_sglang.backend_module not in sys.modules


def test_factory_replaces_builtin_and_loads_backend_on_demand(fake_sglang):
    factory = fake_sglang.factory
    other = object()
    factory._registry.update(mooncake={"builtin": True}, other=other)
    plugin = importlib.import_module("mooncake_sglang_backend.plugin")
    plugin.register()

    entry = factory._registry["mooncake"]
    assert entry["module_path"] == "mooncake_sglang_backend.backend"
    assert entry["class_name"] == "MooncakeKvcsHiCacheBackend"
    assert factory._registry["other"] is other
    assert fake_sglang.backend_module not in sys.modules
    backend_class = entry["loader"]()
    assert issubclass(backend_class, fake_sglang.parent)
    backend = backend_class(fake_sglang.config())
    assert backend.prefix_registered is True


@pytest.fixture
def project_metadata():
    path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    with path.open("rb") as source:
        return tomllib.load(source)["project"]


@pytest.mark.parametrize(
    ("field", "expected"), [("version", "0.1.0"), ("requires-python", ">=3.10")]
)
def test_project_version_and_python_requirement(project_metadata, field, expected):
    assert project_metadata[field] == expected


def test_exact_sglang_dependency(project_metadata):
    dependencies = project_metadata["dependencies"]
    assert "sglang==0.5.20" in dependencies
    assert [item for item in dependencies if item.lower().startswith("sglang")] == [
        "sglang==0.5.20"
    ]


def test_general_plugin_entry_point(project_metadata):
    assert (
        project_metadata["entry-points"]["sglang.srt.plugins"]["mooncake_kvcs_prefix"]
        == "mooncake_sglang_backend.plugin:register"
    )
