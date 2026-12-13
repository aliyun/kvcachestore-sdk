import hashlib
import importlib
import importlib.util
import io
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import tarfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

ROOT = Path(__file__).resolve().parent
SHA = "a" * 40
SDK_SHA = "b" * 40
VERSION = "0.3.12.post1"
BASE_TAG = f"{VERSION}-pr123-{SHA[:12]}-kvcs0.6.0"
TAG = BASE_TAG + "-amd64"


@pytest.fixture
def artifacts(tmp_path):
    """Synthetic ZIP metadata/evidence only; no native or GPU release was built."""
    for name, version, wheel_tag in (
        ("mooncake_transfer_engine", VERSION, "cp312-cp312-manylinux_2_35_x86_64"),
        ("mooncake_vllm_connector", "0.2.0", "py3-none-any"),
        ("mooncake_sglang_backend", "0.1.0", "py3-none-any"),
    ):
        filename = f"{name}-{version}-{wheel_tag}.whl"
        with zipfile.ZipFile(tmp_path / filename, "w") as archive:
            archive.writestr(
                f"{name}-{version}.dist-info/METADATA",
                f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
                + (
                    "Requires-Dist: sglang==0.5.20\n"
                    if name == "mooncake_sglang_backend"
                    else ""
                ),
            )
            archive.writestr(
                f"{name}-{version}.dist-info/WHEEL",
                f"Wheel-Version: 1.0\nTag: {wheel_tag}\n",
            )
    for name, content in {
        "MOONCAKE_SHA": SHA,
        "SDK_SHA": SDK_SHA,
        "KVCS_APT_VERSION": "0.6.0-1",
        "KVCS_PC_VERSION": "0.6.0",
        "install.sh": "synthetic fixture",
        "launch.sh": "synthetic fixture",
        "launch-sglang.sh": "synthetic fixture",
        "kv-transfer-config.json": "{}",
        "release_manifest.py": "# synthetic fixture",
    }.items():
        (tmp_path / name).write_text(content + "\n")
    (tmp_path / "native-build-evidence.json").write_text(
        json.dumps(
            {
                "synthetic_fixture": True,
                "schema_version": 1,
                "mooncake_sha": SHA,
                "sdk_sha": SDK_SHA,
                "platform": "linux/amd64",
                "python": "3.12",
                "checks": {
                    name: "passed"
                    for name in (
                        "wheel_build",
                        "native_import",
                        "master_version",
                        "client_version",
                        "libkvcs_link",
                    )
                },
                "observed": {
                    "libkvcs_runtime_apt": "0.6.0-1",
                    "libkvcs_dev_apt": "0.6.0-1",
                    "libkvcs_pkg_config": "0.6.0",
                    "native_distribution_version": VERSION,
                    "master_version": "synthetic mooncake_master 0.3.14",
                    "client_version": "synthetic mooncake_client 0.3.14",
                },
            }
        )
    )
    subprocess.run(command(tmp_path, stage="build"), check=True, capture_output=True)
    return tmp_path


def command(root, *, sha=SHA, tag=TAG, stage="release"):
    result = [
        sys.executable,
        str(ROOT / "release_manifest.py"),
        str(root),
        "--stage",
        stage,
        "--mooncake-sha",
        sha,
        "--sdk-sha",
        SDK_SHA,
        "--mooncake-pr",
        "123",
        "--image",
        f"ghcr.io/aliyun/kvcs/mooncake:{tag}",
    ]
    if stage == "release":
        result += ["--digest", "sha256:" + "c" * 64]
    return result


def test_manifest_uses_wheel_metadata_and_hashes(artifacts):
    result = subprocess.run(
        command(artifacts), capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == BASE_TAG
    manifest = json.loads((artifacts / "release-manifest.json").read_text())
    assert manifest["native_version"] == VERSION
    assert manifest["connector_version"] == "0.2.0"
    assert manifest["sglang_backend_version"] == "0.1.0"
    assert manifest["sglang_backend_wheel"].startswith("mooncake_sglang_backend-0.1.0-")
    assert manifest["libkvcs_apt_version"] == "0.6.0-1"
    assert manifest["libkvcs_version"] == "0.6.0"
    assert (
        manifest["observed_versions"]["master_version"]
        == "synthetic mooncake_master 0.3.14"
    )
    assert manifest["stage"] == "release"
    assert "build-manifest.json" in manifest["files"]
    assert manifest["minimum_glibc"] == [2, 35]
    assert manifest["verification"]["gpu"] == "not_run"
    assert manifest["verification"]["restart_recovery"] == "not_run"
    assert manifest["verification"]["anonymous_image_pull"] == "not_run"
    for filename, expected in manifest["files"].items():
        assert (
            hashlib.sha256((artifacts / filename).read_bytes()).hexdigest() == expected
        )
    checked = subprocess.run(
        ["sha256sum", "--check", "SHA256SUMS"],
        cwd=artifacts,
        capture_output=True,
        text=True,
        check=False,
    )
    assert checked.returncode == 0, checked.stderr


def test_manifest_records_successful_anonymous_image_pull(artifacts):
    subprocess.run(command(artifacts) + ["--anonymous-image-pull"], check=True)
    manifest = json.loads((artifacts / "release-manifest.json").read_text())
    assert manifest["verification"]["anonymous_image_pull"] == "passed"


@pytest.mark.parametrize(
    "sha,tag", [("abc1234", TAG), (SHA, "latest"), (SHA, "mainline")]
)
def test_manifest_rejects_unpinned_or_floating_release(artifacts, sha, tag):
    result = subprocess.run(
        command(artifacts, sha=sha, tag=tag),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert (
        json.loads((artifacts / "release-manifest.json").read_text())["stage"]
        == "build"
    )


@pytest.mark.parametrize(
    "marker,value",
    [
        ("MOONCAKE_SHA", "d" * 40),
        ("SDK_SHA", "e" * 40),
        ("KVCS_APT_VERSION", "0.6.0"),
        ("KVCS_PC_VERSION", "0.6.0-1"),
    ],
)
def test_manifest_rejects_marker_and_component_apt_mismatch(artifacts, marker, value):
    (artifacts / marker).write_text(value + "\n")
    result = subprocess.run(
        command(artifacts), capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert marker in result.stderr
    assert (
        json.loads((artifacts / "release-manifest.json").read_text())["stage"]
        == "build"
    )


@pytest.mark.parametrize("failure", ["missing", "import", "service", "apt", "identity"])
def test_manifest_requires_native_build_evidence(artifacts, failure):
    path = artifacts / "native-build-evidence.json"
    evidence = json.loads(path.read_text())
    if failure == "missing":
        path.unlink()
    else:
        if failure == "import":
            evidence["checks"]["native_import"] = "not_run"
        elif failure == "service":
            evidence["observed"]["client_version"] = ""
        elif failure == "apt":
            evidence["observed"]["libkvcs_dev_apt"] = "0.6.0"
        else:
            evidence["mooncake_sha"] = "d" * 40
        path.write_text(json.dumps(evidence))
    result = subprocess.run(
        command(artifacts), capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert (
        json.loads((artifacts / "release-manifest.json").read_text())["stage"]
        == "build"
    )


@pytest.mark.parametrize(
    "failure", ["hash", "manifest", "missing_manifest", "self_digest"]
)
def test_release_stage_verifies_existing_build_bundle(artifacts, failure):
    path = artifacts / "build-manifest.json"
    if failure == "hash":
        (artifacts / "install.sh").write_text("tampered\n")
    elif failure == "missing_manifest":
        path.unlink()
    else:
        manifest = json.loads(path.read_text())
        if failure == "self_digest":
            manifest["image_digest"] = "sha256:" + "c" * 64
        else:
            manifest["files"]["install.sh"] = "0" * 64
        path.write_text(json.dumps(manifest))
        # Rehashing the bundle cannot hide corruption of the build manifest.
        update_checksums(artifacts)
    result = subprocess.run(
        command(artifacts), capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert (
        json.loads((artifacts / "release-manifest.json").read_text())["stage"]
        == "build"
    )


def test_release_manifest_cannot_be_rebound_or_omit_digest(artifacts):
    subprocess.run(command(artifacts), check=True, capture_output=True)
    published = (artifacts / "release-manifest.json").read_bytes()
    result = subprocess.run(
        command(artifacts), capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert (artifacts / "release-manifest.json").read_bytes() == published
    result = subprocess.run(
        command(artifacts)[:-2], capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert "immutable image digest" in result.stderr


@pytest.mark.parametrize("arch", ["amd64", "arm64"])
def test_synthetic_native_architecture_and_compressed_auditwheel_tags(artifacts, arch):
    """Metadata fixtures, not ARM64 image build or smoke evidence."""
    wheel_arch = "x86_64" if arch == "amd64" else "aarch64"
    native = next(artifacts.glob("mooncake_transfer_engine-*.whl"))
    with zipfile.ZipFile(native) as archive:
        entries = {name: archive.read(name) for name in archive.namelist()}
    native.unlink()
    platform_tags = f"manylinux_2_34_{wheel_arch}.manylinux_2_35_{wheel_arch}"
    new_native = (
        artifacts
        / f"mooncake_transfer_engine-{VERSION}-cp312-cp312-{platform_tags}.whl"
    )
    with zipfile.ZipFile(new_native, "w") as archive:
        for name, content in entries.items():
            if name.endswith("WHEEL"):
                content = (
                    "Wheel-Version: 1.0\n"
                    + "".join(
                        f"Tag: cp312-cp312-{tag}\n" for tag in platform_tags.split(".")
                    )
                ).encode()
            archive.writestr(name, content)
    evidence_path = artifacts / "native-build-evidence.json"
    evidence = json.loads(evidence_path.read_text())
    evidence["platform"] = "linux/" + arch
    evidence_path.write_text(json.dumps(evidence))
    for name in ("build-manifest.json", "release-manifest.json", "SHA256SUMS"):
        (artifacts / name).unlink()
    tag = BASE_TAG + "-" + arch
    subprocess.run(
        command(artifacts, stage="build", tag=tag), check=True, capture_output=True
    )
    subprocess.run(command(artifacts, tag=tag), check=True, capture_output=True)
    manifest = json.loads((artifacts / "release-manifest.json").read_text())
    assert manifest["platform"] == "linux/" + arch
    assert manifest["native_wheel"] == new_native.name
    assert manifest["verification"]["gpu"] == "not_run"


def update_checksums(root):
    (root / "SHA256SUMS").write_text(
        "".join(
            f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
            for p in sorted(root.iterdir())
            if p.name != "SHA256SUMS"
        )
    )


def test_build_stage_has_no_self_digest_and_no_acceptance_claims(artifacts):
    manifest = json.loads((artifacts / "build-manifest.json").read_text())
    assert manifest["stage"] == "build"
    assert "image_digest" not in manifest
    assert "build-manifest.json" not in manifest["files"]
    assert manifest["verification"]["native_build"] == "passed"
    assert all(
        value == "not_run"
        for key, value in manifest["verification"].items()
        if key != "native_build"
    )
    assert json.loads((artifacts / "release-manifest.json").read_text()) == manifest
    assert "release-manifest.json" not in manifest["files"]
    for name in ("build-manifest.json", "release-manifest.json", "SHA256SUMS"):
        (artifacts / name).unlink()
    result = subprocess.run(
        command(artifacts, stage="build")
        + [
            "--digest",
            "sha256:" + "c" * 64,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "self-referential" in result.stderr


@pytest.mark.parametrize(
    "failure",
    ["missing_backend", "backend_version", "backend_dependency", "name", "native_tag"],
)
def test_manifest_validates_three_wheel_metadata(artifacts, failure):
    backend = next(artifacts.glob("mooncake_sglang_backend-*.whl"))
    if failure == "missing_backend":
        backend.unlink()
    else:
        path = (
            next(artifacts.glob("mooncake_transfer_engine-*.whl"))
            if failure == "native_tag"
            else backend
        )
        with zipfile.ZipFile(path) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        for name, content in entries.items():
            if name.endswith("METADATA"):
                if failure == "backend_version":
                    content = content.replace(b"Version: 0.1.0", b"Version: 0.2.0")
                elif failure == "backend_dependency":
                    content = content.replace(b"sglang==0.5.20", b"sglang==0.5.19")
                elif failure == "name":
                    content = content.replace(
                        b"Name: mooncake_sglang_backend", b"Name: other"
                    )
            elif failure == "native_tag":
                content = content.replace(b"x86_64", b"aarch64")
            entries[name] = content
        with zipfile.ZipFile(path, "w") as archive:
            for name, content in entries.items():
                archive.writestr(name, content)
    result = subprocess.run(
        command(artifacts), capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert (
        json.loads((artifacts / "release-manifest.json").read_text())["stage"]
        == "build"
    )


@pytest.fixture
def build_stubs(tmp_path):
    """Fake git/Docker boundaries exercise shell routing, not real image builds."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sdk = tmp_path / "sdk"
    sdk.mkdir()
    log = tmp_path / "calls.jsonl"
    archive_path = tmp_path / "sdk.tar"
    with tarfile.open(archive_path, "w") as archive:
        for name in (
            "docker/mooncake/release.Dockerfile",
            "docker/mooncake/release_manifest.py",
            "docker/mooncake/delivery/install.sh",
            "docker/mooncake/delivery/launch.sh",
            "integrations/mooncake-vllm-connector/pyproject.toml",
            "integrations/mooncake-sglang-backend/pyproject.toml",
        ):
            content = b"synthetic archived HEAD content\n"
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    scripts = {
        "git": """import json, os, pathlib, sys
args = sys.argv[1:]
with open(os.environ['TEST_LOG'], 'a') as log:
    log.write(json.dumps(['git', *args]) + '\\n')
if 'rev-parse' in args:
    if '--show-toplevel' in args:
        print(os.environ['TEST_SDK'])
    elif '-C' in args and args[args.index('-C') + 1] == os.environ['TEST_SDK']:
        print(os.environ['TEST_SDK_SHA'])
    else:
        print(os.environ.get('TEST_SOURCE_SHA', os.environ['TEST_SHA']))
elif 'init' in args:
    source = pathlib.Path(args[-1])
    source.mkdir(parents=True)
    (source / 'pyproject.toml').write_text('[project]\\nversion = "0.3.12.post1"\\n')
    (source / 'docker').mkdir()
    (source / 'docker/mooncake.Dockerfile').write_text('ARG WITH_KVCS\\nARG KVCS_VERSION\\n')
elif 'archive' in args:
    if os.environ.get('TEST_ARCHIVE_MISSING'):
        sys.exit(1)
    sys.stdout.buffer.write(pathlib.Path(os.environ['TEST_ARCHIVE']).read_bytes())
""",
        "docker": """import json, os, pathlib, sys
args = sys.argv[1:]
with open(os.environ['TEST_LOG'], 'a') as log:
    log.write(json.dumps(['docker', *args]) + '\\n')
if 'inspect' in args:
    failure = os.environ.get('TEST_INSPECT', 'absent')
    if failure == 'exists':
        sys.exit(0)
    message = 'manifest unknown' if failure == 'absent' else failure
    if failure == 'not_found':
        message = 'ERROR: ' + args[-1] + ': not found'
    print(message, file=sys.stderr)
    sys.exit(1)
if args[:2] == ['buildx', 'build']:
    content = pathlib.Path('.kvcs-delivery/sglang-backend/pyproject.toml').read_text()
    assert content == 'synthetic archived HEAD content\\n'
""",
        "uname": "import os; print(os.environ.get('TEST_HOST', 'x86_64'))\n",
    }
    for name, script in scripts.items():
        path = bin_dir / name
        path.write_text(f"#!{sys.executable}\n" + script)
        path.chmod(0o755)
    env = {
        **os.environ,
        "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
        "TEST_SDK": str(sdk),
        "TEST_SDK_SHA": SDK_SHA,
        "TEST_SHA": SHA,
        "TEST_LOG": str(log),
        "TEST_ARCHIVE": str(archive_path),
        "TMPDIR": str(tmp_path),
        "MOONCAKE_REF": SHA,
        "KVCS_VERSION": "0.6.0",
        "BUILD_JOBS": "2",
        "IMAGE_NAME": "ghcr.io/aliyun/kvcs/mooncake:" + TAG,
        "MOONCAKE_CPU_RELEASE": "0",
        "MOONCAKE_DRY_RUN": "0",
    }
    return env, log


def run_build(stubs, **overrides):
    env, log = stubs
    result = subprocess.run(
        ["bash", str(ROOT / "build.sh")],
        env={**env, **overrides},
        capture_output=True,
        text=True,
        check=False,
    )
    calls = (
        [json.loads(line) for line in log.read_text().splitlines()]
        if log.exists()
        else []
    )
    return result, calls


@pytest.mark.parametrize("arch,host", [("amd64", "x86_64"), ("arm64", "aarch64")])
@pytest.mark.parametrize("not_found", ["absent", "not_found"])
def test_ordinary_build_automatically_routes_cpu_release(
    build_stubs, arch, host, not_found
):
    result, calls = run_build(
        build_stubs,
        IMAGE_NAME=f"ghcr.io/aliyun/kvcs/mooncake:{BASE_TAG}-{arch}",
        TEST_HOST=host,
        TEST_INSPECT=not_found,
    )
    assert result.returncode == 0, result.stderr
    build = next(c for c in calls if c[:3] == ["docker", "buildx", "build"])
    assert build[build.index("--platform") + 1] == f"linux/{arch}"
    assert "KVCS_APT_VERSION=0.6.0-1" in build
    archive = next(c for c in calls if "archive" in c)
    assert SDK_SHA in archive
    assert "integrations/mooncake-sglang-backend" in archive
    assert "docker/mooncake/release_manifest.py" in archive
    inspections = [c for c in calls if "inspect" in c]
    assert len(inspections) == 2
    assert any(f"ghcr.io/aliyun/kvcs/mooncake:{BASE_TAG}" in c for c in inspections)


@pytest.mark.parametrize(
    "overrides",
    [
        {"MOONCAKE_REF": "main"},
        {"KVCS_VERSION": "0.6.1"},
        {"IMAGE_NAME": f"ghcr.io/aliyun/kvcs/mooncake:{TAG.replace('pr123', 'pr0')}"},
        {
            "IMAGE_NAME": f"ghcr.io/aliyun/kvcs/mooncake:{TAG.replace('pr123', 'pr0123')}"
        },
        {
            "IMAGE_NAME": f"ghcr.io/aliyun/kvcs/mooncake:{TAG.replace(VERSION, '0.3.14')}"
        },
        {
            "IMAGE_NAME": f"ghcr.io/aliyun/kvcs/mooncake:{TAG.replace(SHA[:12], 'd' * 12)}"
        },
        {"IMAGE_NAME": f"ghcr.io/aliyun/kvcs/mooncake:{BASE_TAG}-arm64"},
        {"IMAGE_NAME": f"ghcr.io/aliyun/kvcs/mooncake:{BASE_TAG}"},
        {
            "MOONCAKE_CPU_RELEASE": "1",
            "IMAGE_NAME": "ghcr.io/aliyun/kvcs/mooncake:latest-amd64",
        },
        {
            "MOONCAKE_CPU_RELEASE": "1",
            "IMAGE_NAME": "ghcr.io/aliyun/kvcs/mooncake:mainline-amd64",
        },
        {"TEST_SOURCE_SHA": "d" * 40},
        {"TEST_ARCHIVE_MISSING": "1"},
    ],
)
def test_cpu_routing_invalid_boundaries_fail_before_build(build_stubs, overrides):
    result, calls = run_build(build_stubs, **overrides)
    assert result.returncode != 0
    assert not any(c[:3] == ["docker", "buildx", "build"] for c in calls)


@pytest.mark.parametrize(
    "failure",
    ["exists", "unauthorized", "connection timeout", "manifest unknown: denied"],
)
def test_cpu_release_tag_absence_fails_closed(build_stubs, failure):
    result, calls = run_build(build_stubs, TEST_INSPECT=failure)
    assert result.returncode != 0
    assert not any(c[:3] == ["docker", "buildx", "build"] for c in calls)


@pytest.mark.parametrize("tag", ["mainline-amd64", "latest-amd64", "0.6.0-amd64"])
def test_floating_or_ordinary_tags_retain_upstream_path(build_stubs, tag):
    result, calls = run_build(
        build_stubs,
        MOONCAKE_REF="main",
        MOONCAKE_DRY_RUN="1",
        IMAGE_NAME="ghcr.io/aliyun/kvcs/mooncake:" + tag,
    )
    assert result.returncode == 0, result.stderr
    assert "Dry run complete" in result.stdout
    assert not any("archive" in c for c in calls)


def _install_fixture_wheel(root, name, version, marker):
    wheel = root / f"{name}-{version}-py3-none-any.whl"
    package = "mooncake" if name == "mooncake_transfer_engine" else name
    files = {f"{package}/__init__.py": f"MARKER = {marker!r}\n"}
    if package == "mooncake":
        files["mooncake/store.py"] = (
            f"MARKER = {marker!r}\n"
            "class MooncakeDistributedStore:\n"
            "    safe_close_supported = True\n"
            "    def register_key_prefixes(self, prefixes):\n"
            "        return 0\n"
        )
    info = f"{name}-{version}.dist-info"
    files[f"{info}/METADATA"] = (
        f"Metadata-Version: 2.1\nName: {name.replace('_', '-')}\nVersion: {version}\n"
    )
    files[f"{info}/WHEEL"] = (
        "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    )
    files[f"{info}/RECORD"] = ""
    with zipfile.ZipFile(wheel, "w") as archive:
        for filename, content in files.items():
            archive.writestr(filename, content)
    return wheel


@pytest.mark.skipif(
    sys.platform != "linux"
    or platform.machine() != "x86_64"
    or sys.version_info[:2] != (3, 12),
    reason="Installer regression requires Linux amd64 and CPython 3.12",
)
@pytest.mark.parametrize("framework", ["vllm", "sglang"])
def test_install_replaces_same_version_synthetic_wheels(tmp_path, framework):
    old, release = tmp_path / "old", tmp_path / "release"
    old.mkdir()
    release.mkdir()
    versions = {
        "mooncake_transfer_engine": VERSION,
        "mooncake_vllm_connector": "0.2.0",
        "mooncake_sglang_backend": "0.1.0",
    }
    selected = (
        "mooncake_vllm_connector" if framework == "vllm" else "mooncake_sglang_backend"
    )
    old_wheels = [
        _install_fixture_wheel(old, name, versions[name], "old")
        for name in ("mooncake_transfer_engine", selected)
    ]
    framework_version = "0.34.0" if framework == "vllm" else "0.5.20"
    old_wheels.extend(
        [
            _install_fixture_wheel(old, framework, framework_version, "community"),
            _install_fixture_wheel(old, "torch", "0.0.0", "community"),
        ]
    )
    wheels = {
        name: _install_fixture_wheel(release, name, version, "new")
        for name, version in versions.items()
    }
    manifest = {
        "minimum_glibc": [2, 17],
        "native_wheel": wheels["mooncake_transfer_engine"].name,
        "connector_wheel": wheels["mooncake_vllm_connector"].name,
        "sglang_backend_wheel": wheels["mooncake_sglang_backend"].name,
    }
    (release / "release-manifest.json").write_text(json.dumps(manifest))
    (release / "SHA256SUMS").write_text(
        "".join(
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
            for path in [*wheels.values(), release / "release-manifest.json"]
        )
    )
    (release / "install.sh").write_bytes((ROOT / "delivery/install.sh").read_bytes())
    venv = tmp_path / "venv"
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv)], env=env, check=True
    )
    pip_spec = importlib.util.find_spec("pip")
    assert pip_spec is not None, "Installer regression requires a real pip installation"
    site_packages = venv / "lib/python3.12/site-packages"
    shutil.copytree(Path(pip_spec.origin).parent, site_packages / "pip")
    pip_dist = importlib.import_module("importlib.metadata").distribution("pip")
    pip_info = next(
        path for path in pip_dist.files if str(path).endswith(".dist-info/METADATA")
    )
    pip_info = Path(pip_dist.locate_file(pip_info)).parent
    shutil.copytree(pip_info, site_packages / pip_info.name)
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    python = str(venv / "bin/python")
    subprocess.run(
        [
            python,
            "-m",
            "pip",
            "install",
            "--no-index",
            "--no-deps",
            *map(str, old_wheels),
        ],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    env["PYTHON"] = python
    result = subprocess.run(
        ["bash", str(release / "install.sh"), framework],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    inspect = subprocess.run(
        [
            python,
            "-c",
            "import importlib, json; from importlib import metadata; "
            "names=['mooncake.store', "
            + repr(selected)
            + ", "
            + repr(framework)
            + ", 'torch']; "
            "print(json.dumps({'markers':[importlib.import_module(n).MARKER for n in names], "
            "'versions':[metadata.version(n) for n in "
            + repr(["mooncake-transfer-engine", selected, framework, "torch"])
            + "]}))",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    actual = json.loads(inspect.stdout)
    assert actual["markers"] == ["new", "new", "community", "community"]
    assert actual["versions"] == [
        VERSION,
        versions[selected],
        framework_version,
        "0.0.0",
    ]


def test_sdk_index_pin_is_distinct_from_installed_debian_version():
    recipe = (ROOT / "release.Dockerfile").read_text()
    assert "software-properties-common gpg-agent &&" in recipe
    assert "libkvcs=${KVCS_VERSION}" in recipe
    assert "libkvcs-dev=${KVCS_VERSION}" in recipe
    assert "dpkg-query -W -f '${Version}' libkvcs)\" = \"$KVCS_APT_VERSION" in recipe


def test_install_rejects_unknown_framework_before_modifying_packages():
    result = subprocess.run(
        ["bash", str(ROOT / "delivery/install.sh"), "unknown"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Framework must be vllm or sglang" in result.stderr


@pytest.mark.parametrize("failure", [None, "missing", "url", "checksums"])
def test_anonymous_download_validates_published_assets(tmp_path, monkeypatch, failure):
    source, destination = tmp_path / "source", tmp_path / "download"
    source.mkdir()
    destination.mkdir()
    payloads = {
        "install.sh": b"script\n",
        "SHA256SUMS": (
            hashlib.sha256(b"script\n").hexdigest() + "  install.sh\n"
        ).encode(),
    }
    for name, payload in payloads.items():
        (source / name).write_bytes(payload)
    prefix = f"https://github.com/aliyun/kvcachestore-sdk/releases/download/{TAG}/"
    assets = [
        {
            "name": name,
            "browser_download_url": prefix + urllib.parse.quote(name, safe=""),
        }
        for name in payloads
    ]
    if failure == "missing":
        assets.pop()
    elif failure == "url":
        assets[0]["browser_download_url"] = "https://example.invalid/install.sh"
    elif failure == "checksums":
        payloads["SHA256SUMS"] = b"changed checksums\n"
    calls = []

    def urlopen(url, *, timeout):
        assert isinstance(url, str)
        assert timeout in (60, 120)
        calls.append(url)
        if url.startswith("https://api.github.com/"):
            return io.BytesIO(json.dumps({"assets": assets}).encode())
        return io.BytesIO(payloads[url.rsplit("/", 1)[-1]])

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    spec = importlib.util.spec_from_file_location(
        "release_manifest", ROOT / "release_manifest.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if failure:
        with pytest.raises(SystemExit):
            module.download_release_anonymously(TAG, source, destination)
    else:
        module.download_release_anonymously(TAG, source, destination)
        assert {
            path.name: path.read_bytes() for path in destination.iterdir()
        } == payloads
        assert calls == [
            f"https://api.github.com/repos/aliyun/kvcachestore-sdk/releases/tags/{TAG}",
            *[asset["browser_download_url"] for asset in assets],
        ]


@pytest.fixture
def verifier(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    return importlib.import_module("verify_community")


@pytest.fixture
def engine_mocks(verifier, tmp_path, monkeypatch):
    args = SimpleNamespace(
        framework="vllm",
        model_path=str(tmp_path),
        real_client_address="127.0.0.1:50052",
        metrics_url="http://127.0.0.1:9000/metrics",
        get_counter="physical_get",
        bytes_counter="physical_bytes",
        delivery_dir=ROOT / "delivery",
    )
    state = SimpleNamespace(args=args, launches=[], requests=[], events=[])
    state.processes = [Mock(pid=47101), Mock(pid=47102)]
    for process in state.processes:
        process.poll.return_value = None
        process.wait.return_value = 0
    state.tokenizer = Mock()
    state.tokenizer.from_pretrained.return_value.encode.return_value = [7] * 2048
    monkeypatch.setitem(
        sys.modules, "transformers", SimpleNamespace(AutoTokenizer=state.tokenizer)
    )
    monkeypatch.setenv("VLLM_IMAGE_TAG", "v0.34.0-x86_64")

    def start(command, **kwargs):
        index = len(state.launches)
        state.events.append(f"start{index}")
        state.launches.append((command, kwargs))
        kwargs["stdout"].write(f"owned engine {index}\n".encode())
        return state.processes[index]

    state.start = Mock(side_effect=start)
    monkeypatch.setattr(verifier.subprocess, "Popen", state.start)
    state.killpg = Mock()
    monkeypatch.setattr(verifier.os, "killpg", state.killpg)
    listener = Mock()
    listener.__enter__ = Mock(return_value=listener)
    listener.__exit__ = Mock(return_value=False)
    listener.getsockname.side_effect = [("127.0.0.1", 41201), ("127.0.0.1", 41202)]
    state.listener = listener
    monkeypatch.setattr(verifier.socket, "socket", Mock(return_value=listener))

    def http(request, *, timeout, data=None):
        if data is not None:
            request = urllib.request.Request(request, data=data)
        if isinstance(request, str):
            assert request in (
                "http://127.0.0.1:41201/health",
                "http://127.0.0.1:41202/health",
            )
            assert 0 < timeout <= 5
            response = io.BytesIO(b"")
        else:
            assert timeout == 120
            state.requests.append(request)
            state.events.append("inference")
            response = io.BytesIO(
                json.dumps({"choices": [{"text": "ok"}], "text": "ok"}).encode()
            )
        response.status = 200
        return response

    state.http = Mock(side_effect=http)
    monkeypatch.setattr(verifier, "http_open", state.http)
    values = iter((100, 1000, 102, 1500))

    def metric(url, name):
        assert url == args.metrics_url
        assert name in (args.get_counter, args.bytes_counter)
        state.events.append(name)
        return next(values)

    state.metric = Mock(side_effect=metric)
    monkeypatch.setattr(verifier, "counter", state.metric)
    return state


@pytest.mark.parametrize("framework", ["vllm", "sglang"])
def test_mock_verifier_rejects_bad_delivered_launcher(
    verifier, engine_mocks, tmp_path, framework
):
    state = engine_mocks
    state.args.framework = framework
    delivery = tmp_path / "delivered"
    delivery.mkdir()
    launch = delivery / ("launch.sh" if framework == "vllm" else "launch-sglang.sh")
    launch.write_text("#!/bin/bash\nexit 17\n")
    state.args.delivery_dir = delivery
    original_start = state.start.side_effect

    def start(command, **kwargs):
        process = original_start(command, **kwargs)
        if command[1] == str(launch):
            process.poll.return_value = 17
        return process

    state.start.side_effect = start
    with pytest.raises(RuntimeError, match="Engine exited before readiness"):
        verifier.engine_acceptance(state.args)
    assert state.launches[0][0][1] == str(launch)


@pytest.mark.parametrize("framework", ["vllm", "sglang"])
def test_mock_engine_orchestration_two_lifetimes(
    verifier, engine_mocks, framework, capsys
):
    state = engine_mocks
    state.args.framework = framework
    result = verifier.engine_acceptance(state.args)
    assert result["engine_initialization"] == "passed"
    assert result["inference"] == "passed"
    assert result["engine_shutdown"] == "passed"
    assert result["engine_restart_read"] == "passed"
    assert result["engine_restart_kvcs_get_delta"] == 2
    assert result["engine_restart_kvcs_byte_delta"] == 500
    assert "restart_recovery" not in result
    assert "gpu" not in result
    assert state.events == [
        "start0",
        "inference",
        "start1",
        "physical_get",
        "physical_bytes",
        "inference",
        "physical_get",
        "physical_bytes",
    ]
    assert len(state.requests) == 2
    assert state.requests[0].data == state.requests[1].data
    state.tokenizer.from_pretrained.assert_called_once_with(
        state.args.model_path, local_files_only=True
    )
    state.listener.bind.assert_has_calls(
        [call(("127.0.0.1", 0)), call(("127.0.0.1", 0))]
    )
    prefixes = []
    for index, (command, options) in enumerate(state.launches):
        assert command[0] == "/bin/bash"
        assert command[1] == str(
            ROOT
            / "delivery"
            / ("launch.sh" if framework == "vllm" else "launch-sglang.sh")
        )
        assert command[-4:] == ["--host", "127.0.0.1", "--port", str(41201 + index)]
        assert options["start_new_session"] is True
        assert options["stderr"] == subprocess.STDOUT
        assert "shell" not in options
        env = options["env"]
        prefixes.append(env["MOONCAKE_CACHE_PREFIX"])
        assert env["MODEL"] == state.args.model_path
        assert env["REAL_CLIENT_ADDRESS"] == state.args.real_client_address
        assert env["MOONCAKE_LOCAL_BUFFER_SIZE"] == str(16 * 1024 * 1024)
        assert env["MOONCAKE_READ_BUFFER_SIZE"] == str(128 * 1024 * 1024)
        assert env["MOONCAKE_WRITE_BUFFER_SIZE"] == str(128 * 1024 * 1024)
        payload = json.loads(state.requests[index].data)
        if framework == "vllm":
            assert command[2:10] == [
                "--tensor-parallel-size",
                "1",
                "--max-model-len",
                "4096",
                "--max-num-seqs",
                "1",
                "--gpu-memory-utilization",
                "0.5",
            ]
            assert payload["prompt"] == [7] * 1024
            assert payload["max_tokens"] == 2
            assert payload["temperature"] == 0
        else:
            assert command[2:10] == [
                "--tp-size",
                "1",
                "--context-length",
                "4096",
                "--max-running-requests",
                "1",
                "--mem-fraction-static",
                "0.5",
            ]
            extra = json.loads(
                command[command.index("--hicache-storage-backend-extra-config") + 1]
            )
            assert extra["extra_backend_tag"] == prefixes[-1]
            assert extra["standalone_storage"] is True
            assert extra["global_segment_size"] == 0
            assert extra["client_server_address"] == state.args.real_client_address
            assert "--skip-server-warmup" in command
            assert env["SGLANG_ENABLE_HEALTH_ENDPOINT_GENERATION"] == "false"
            assert payload["input_ids"] == [7] * 1024
            assert payload["sampling_params"] == {"max_new_tokens": 2, "temperature": 0}
        state.processes[index].terminate.assert_called_once_with()
        state.processes[index].wait.assert_called_once_with(timeout=60)
    assert prefixes[0] == prefixes[1] == result["engine_cache_prefix"]
    assert prefixes[0].startswith("kvcs-engine-acceptance-")
    state.killpg.assert_not_called()
    assert capsys.readouterr().err == "owned engine 0\nowned engine 1\n"


@pytest.mark.parametrize("lifetime", [0, 1])
@pytest.mark.parametrize(
    "failure",
    [
        "early_exit",
        "startup_timeout",
        "inference_http",
        "empty_response",
        "malformed_response",
        "inference_timeout",
        "shutdown_timeout",
        "unclean_exit",
    ],
)
def test_mock_engine_failure_never_passes_and_cleans_only_own_group(
    verifier, engine_mocks, monkeypatch, lifetime, failure, capsys
):
    state = engine_mocks
    process = state.processes[lifetime]
    original_start = state.start.side_effect
    original_http = state.http.side_effect

    def start(command, **kwargs):
        result = original_start(command, **kwargs)
        if len(state.launches) - 1 == lifetime:
            if failure == "early_exit":
                result.poll.return_value = 1
            elif failure == "startup_timeout":
                monkeypatch.setattr(
                    verifier.time, "monotonic", Mock(side_effect=[0, 601])
                )
            elif failure == "shutdown_timeout":
                result.wait.side_effect = [subprocess.TimeoutExpired(command, 60), 0, 0]
            elif failure == "unclean_exit":
                result.wait.return_value = 1
        return result

    def http(request, *, timeout, data=None):
        if data is not None:
            request = urllib.request.Request(request, data=data)
        if len(state.launches) - 1 == lifetime and not isinstance(request, str):
            if failure == "inference_http":
                raise verifier.urllib.error.HTTPError(
                    request.full_url, 500, "error", {}, None
                )
            if failure == "inference_timeout":
                raise TimeoutError("inference deadline")
            if failure in ("empty_response", "malformed_response"):
                response = io.BytesIO(
                    b'{"choices": [{"text": ""}], "text": ""}'
                    if failure == "empty_response"
                    else b"not JSON"
                )
                response.status = 200
                return response
        return original_http(request, timeout=timeout)

    state.start.side_effect = start
    state.http.side_effect = http
    with pytest.raises((RuntimeError, OSError, ValueError, subprocess.TimeoutExpired)):
        verifier.engine_acceptance(state.args)
    assert len(state.launches) == lifetime + 1
    assert len(state.requests) <= lifetime + 1
    assert state.killpg.call_args_list == [
        call(process.pid, signal.SIGTERM),
        call(process.pid, signal.SIGKILL),
    ]
    assert process.wait.call_args_list[-1].kwargs == {"timeout": 10}
    # Current verifier samples the second lifetime after readiness, before and
    # after inference, excluding startup warmup reads from physical evidence.
    expected_metrics = 0
    if lifetime == 1 and failure not in ("early_exit", "startup_timeout"):
        expected_metrics = 4 if failure in ("shutdown_timeout", "unclean_exit") else 2
    assert state.metric.call_count == expected_metrics
    assert "passed" not in capsys.readouterr().out


@pytest.mark.parametrize("deltas", [(0, 500), (2, 0), (-1, 500), (2, -1)])
def test_mock_second_engine_requires_both_physical_metric_deltas(
    verifier, engine_mocks, deltas
):
    state = engine_mocks
    state.metric.side_effect = [100, 1000, 100 + deltas[0], 1000 + deltas[1]]
    with pytest.raises(RuntimeError, match="Second engine lacks physical"):
        verifier.engine_acceptance(state.args)
    assert len(state.requests) == 2
    state.killpg.assert_not_called()


@pytest.mark.parametrize("model", [None, "/nonexistent-acceptance-model"])
def test_gpu_requires_local_model_before_importing_frameworks(
    verifier, monkeypatch, model
):
    args = [
        "verify_community.py",
        "vllm",
        "--real-client-address",
        "127.0.0.1:50052",
        "--metrics-url",
        "http://127.0.0.1/metrics",
        "--get-counter",
        "get",
        "--bytes-counter",
        "bytes",
        "--delivery-dir",
        str(ROOT / "delivery"),
        "--gpu",
    ]
    if model is not None:
        args.extend(["--model-path", model])
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit) as error:
        verifier.main()
    assert error.value.code == 2


def test_mock_vllm_requires_actual_image_tag(verifier, engine_mocks, monkeypatch):
    monkeypatch.delenv("VLLM_IMAGE_TAG")
    with pytest.raises(RuntimeError, match="actual stock image tag"):
        verifier.engine_acceptance(engine_mocks.args)
    engine_mocks.start.assert_not_called()
