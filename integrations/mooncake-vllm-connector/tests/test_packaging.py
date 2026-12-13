# SPDX-License-Identifier: Apache-2.0
import ast
import os
import subprocess
import sys
from pathlib import Path

import tomllib

PACKAGE = Path(__file__).resolve().parents[1]


def test_static_wheel_metadata_and_no_vllm_import_in_build():
    metadata = tomllib.loads((PACKAGE / "pyproject.toml").read_text())
    assert metadata["project"]["name"] == "mooncake-vllm-connector"
    assert metadata["project"]["version"] == "0.2.0"
    assert metadata["project"]["dependencies"] == ["vllm==0.34.0"]
    assert "dynamic" not in metadata["project"]
    assert metadata["build-system"]["build-backend"] == "setuptools.build_meta"
    for filename in ("LICENSE", "NOTICE"):
        assert (PACKAGE / filename).is_file()


def test_package_import_needs_neither_vllm_nor_torch():
    code = """
import builtins, sys
original = builtins.__import__
def guarded(name, *args, **kwargs):
    if name.split('.')[0] in ('vllm', 'torch', 'mooncake'):
        raise AssertionError('unexpected heavyweight import: ' + name)
    return original(name, *args, **kwargs)
builtins.__import__ = guarded
import mooncake_vllm_connector
assert mooncake_vllm_connector.__version__ == '0.2.0'
"""
    env = {**os.environ, "PYTHONPATH": str(PACKAGE), "PYTHONDONTWRITEBYTECODE": "1"}
    subprocess.run([sys.executable, "-c", code], env=env, check=True, cwd=PACKAGE)


def test_production_no_native_gpu_registration_no_monkeypatch():
    for filename in (PACKAGE / "mooncake_vllm_connector").glob("*.py"):
        source = filename.read_text()
        tree = ast.parse(source)
        assert "monkeypatch" not in source
        assert "cudaMemcpyDefault" not in source
        assert "TransferEngine(" not in source
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert node.func.attr not in (
                    "setup",
                    "init_all",
                    "initAll",
                    "remove_all",
                )
                if node.func.attr == "register_buffer":
                    assert filename.name == "store.py"
                    assert [ast.unparse(arg) for arg in node.args] == [
                        "arena.base",
                        "arena.size",
                    ]
