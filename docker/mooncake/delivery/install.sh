#!/usr/bin/env bash
set -euo pipefail
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
python=${PYTHON:-python3}
framework=${1:?Usage: install.sh vllm|sglang}
"$python" - "$root" "$framework" <<'PY'
import importlib.metadata as metadata
import json
import os
from email.parser import BytesParser
from pathlib import Path
import platform
import subprocess
import sys
from zipfile import ZipFile

root, framework = Path(sys.argv[1]), sys.argv[2]
versions = {"vllm": "0.34.0", "sglang": "0.5.20"}
if framework not in versions:
    raise SystemExit("Framework must be vllm or sglang")
if sys.platform != "linux" or platform.machine() != "x86_64" or sys.version_info[:2] != (3, 12):
    raise SystemExit("Requires Linux amd64 and CPython 3.12")
manifest = json.loads((root / "release-manifest.json").read_text())
glibc = tuple(map(int, os.confstr("CS_GNU_LIBC_VERSION").split()[-1].split(".")))
if glibc < tuple(manifest["minimum_glibc"]):
    raise SystemExit("glibc is older than this release's ABI floor")
if metadata.version(framework).split("+")[0] != versions[framework]:
    raise SystemExit(f"Requires the unmodified community {framework} {versions[framework]} runtime")
for dist in metadata.distributions():
    name = (dist.metadata.get("Name") or "").lower().replace("_", "-")
    if name.startswith("mooncake-transfer-engine-"):
        raise SystemExit(f"Conflicting native distribution: {name}; remove it explicitly before installing")
subprocess.run(["sha256sum", "--check", "SHA256SUMS"], cwd=root, check=True)
wheels = [root / manifest["native_wheel"]]
if framework == "vllm":
    wheels.append(root / manifest["connector_wheel"])
else:
    wheels.append(root / manifest["sglang_backend_wheel"])
for wheel in wheels:
    if wheel.parent != root or not wheel.is_file():
        raise SystemExit("Invalid wheel filename in release manifest")
expected_versions = {}
for wheel in wheels:
    with ZipFile(wheel) as archive:
        info = next(name for name in archive.namelist() if name.endswith(".dist-info/METADATA"))
        info = BytesParser().parsebytes(archive.read(info))
        expected_versions[info["Name"]] = info["Version"]
subprocess.run([sys.executable, "-m", "pip", "install", "--force-reinstall", "--no-index", "--no-deps", *map(str, wheels)], check=True)
for name, version in expected_versions.items():
    if metadata.version(name) != version:
        raise SystemExit(f"Installed version does not match the supplied wheel: {name}")
from mooncake.store import MooncakeDistributedStore
store = MooncakeDistributedStore()
assert type(store.safe_close_supported) is bool
assert callable(store.register_key_prefixes)
print("Installed matching native/framework-adapter artifacts; framework and Torch dependencies were not changed")
PY
