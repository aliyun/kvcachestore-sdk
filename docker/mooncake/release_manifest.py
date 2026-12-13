import argparse
import hashlib
import json
import re
import urllib.parse
import urllib.request
import zipfile
from email.parser import BytesParser
from pathlib import Path


def wheel_version(path):
    with zipfile.ZipFile(path) as archive:
        name = next(n for n in archive.namelist() if n.endswith(".dist-info/METADATA"))
        return BytesParser().parsebytes(archive.read(name))["Version"]


def download_release_anonymously(tag, source, destination):
    source, destination = Path(source), Path(destination)
    api = (
        "https://api.github.com/repos/aliyun/kvcachestore-sdk/releases/tags/"
        + urllib.parse.quote(tag, safe="")
    )
    with urllib.request.urlopen(api, timeout=60) as response:
        release = json.load(response)
    expected = {path.name for path in source.iterdir() if path.is_file()}
    assets = release["assets"]
    if len(assets) != len(expected) or {asset["name"] for asset in assets} != expected:
        raise SystemExit(
            "Anonymous Release assets differ from the published artifact set"
        )
    prefix = (
        "https://github.com/aliyun/kvcachestore-sdk/releases/download/"
        + urllib.parse.quote(tag, safe="")
        + "/"
    )
    for asset in assets:
        name = asset["name"]
        if name != Path(name).name or name in (".", ".."):
            raise SystemExit("Invalid Release asset name")
        url = asset["browser_download_url"]
        if url != prefix + urllib.parse.quote(name, safe=""):
            raise SystemExit("Unexpected Release asset URL")
        with (
            urllib.request.urlopen(url, timeout=120) as response,
            (destination / name).open("wb") as output,
        ):
            while chunk := response.read(1024 * 1024):
                output.write(chunk)
    if (destination / "SHA256SUMS").read_bytes() != (
        source / "SHA256SUMS"
    ).read_bytes():
        raise SystemExit(
            "Anonymous checksums differ from the locally published checksums"
        )
    validate_checksums(destination)


IMAGE_REPOSITORY = "ghcr.io/aliyun/kvcs/mooncake"
PAYLOAD_FILES = {
    "MOONCAKE_SHA",
    "SDK_SHA",
    "KVCS_APT_VERSION",
    "KVCS_PC_VERSION",
    "native-build-evidence.json",
    "install.sh",
    "launch.sh",
    "launch-sglang.sh",
    "kv-transfer-config.json",
    "release_manifest.py",
}
NOT_RUN = {
    name: "not_run"
    for name in (
        "framework_runtime",
        "engine_initialization",
        "inference",
        "engine_shutdown",
        "engine_restart_read",
        "kvcs_read_write_prefix",
        "gpu",
        "restart_recovery",
    )
}


def wheel_metadata(path):
    with zipfile.ZipFile(path) as archive:
        names = [n for n in archive.namelist() if n.endswith(".dist-info/METADATA")]
        if len(names) != 1:
            raise ValueError(
                "wheel must contain exactly one distribution metadata file"
            )
        metadata = BytesParser().parsebytes(archive.read(names[0]))
        wheel = BytesParser().parsebytes(
            archive.read(names[0].removesuffix("METADATA") + "WHEEL")
        )
    return metadata, wheel.get_all("Tag", [])


def hashes(paths):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(paths)}


def validate_checksums(root):
    expected = hashes(p for p in root.iterdir() if p.name != "SHA256SUMS")
    actual = {}
    for line in (root / "SHA256SUMS").read_text().splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([^/]+)", line)
        if not match or match[2] in actual:
            raise ValueError("invalid or duplicate checksum entry")
        actual[match[2]] = match[1]
    if actual != expected:
        raise ValueError("bundle checksums or exact artifact set do not match")


def inspect_bundle(root, mooncake_sha, sdk_sha, pr, image):
    if not all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (mooncake_sha, sdk_sha)):
        raise ValueError("source revisions must be full 40-character SHAs")
    if pr <= 0:
        raise ValueError("requires a real positive PR number")
    for path in root.iterdir():
        if path.is_symlink() or not path.is_file():
            raise ValueError("bundle must contain only regular files")
    for filename, supplied in (("MOONCAKE_SHA", mooncake_sha), ("SDK_SHA", sdk_sha)):
        if (root / filename).read_text().strip() != supplied:
            raise ValueError(
                f"{filename} marker does not match supplied source revision"
            )
    if (root / "KVCS_APT_VERSION").read_text().strip() != "0.6.0-1":
        raise ValueError("KVCS_APT_VERSION must be the full Debian version 0.6.0-1")
    if (root / "KVCS_PC_VERSION").read_text().strip() != "0.6.0":
        raise ValueError("KVCS_PC_VERSION must be the component version 0.6.0")

    wheels, versions, native_tags = {}, {}, []
    for key, distribution, required_version in (
        ("native", "mooncake_transfer_engine", None),
        ("connector", "mooncake_vllm_connector", "0.2.0"),
        ("sglang_backend", "mooncake_sglang_backend", "0.1.0"),
    ):
        candidates = list(root.glob(f"{distribution}-*.whl"))
        if len(candidates) != 1:
            raise ValueError(f"requires exactly one {distribution} wheel")
        path = candidates[0]
        metadata, tags = wheel_metadata(path)
        if (metadata["Name"] or "").lower().replace("-", "_") != distribution:
            raise ValueError(f"wrong distribution metadata in {path.name}")
        version = metadata["Version"] or ""
        if not re.fullmatch(r"[0-9][a-zA-Z0-9_.+]*", version):
            raise ValueError("invalid wheel metadata version")
        if required_version and version != required_version:
            raise ValueError(f"{distribution} must be {required_version}")
        if not path.name.startswith(f"{distribution}-{version}-"):
            raise ValueError("wheel filename and metadata version differ")
        if key == "sglang_backend" and not any(
            re.fullmatch(r"sglang\s*==\s*0\.5\.20", requirement)
            for requirement in metadata.get_all("Requires-Dist", [])
        ):
            raise ValueError("SGLang backend must require sglang==0.5.20")
        if key == "native":
            native_tags = tags
        wheels[key + "_wheel"] = path.name
        versions[key + "_version"] = version

    image_match = re.fullmatch(
        re.escape(IMAGE_REPOSITORY) + r":(.+)-(amd64|arm64)", image
    )
    if not image_match:
        raise ValueError(
            "requires an independent architecture-qualified GHCR image tag"
        )
    base_tag, arch = image_match.groups()
    expected_base = (
        f"{versions['native_version'].replace('+', '-')}-pr{pr}-"
        f"{mooncake_sha[:12]}-kvcs0.6.0"
    )
    if base_tag != expected_base or len(base_tag + "-" + arch) > 128:
        raise ValueError(f"image tag must be {expected_base}-{arch}")
    wheel_arch = {"amd64": "x86_64", "arm64": "aarch64"}[arch]
    native_tag = f"cp312-cp312-manylinux_2_35_{wheel_arch}"
    filename_tags = wheels["native_wheel"].removesuffix(".whl").rsplit("-", 3)[1:]
    if (
        native_tag not in native_tags
        or filename_tags[:2] != ["cp312", "cp312"]
        or f"manylinux_2_35_{wheel_arch}" not in filename_tags[2].split(".")
        or any(
            not tag.endswith("_" + wheel_arch) for tag in filename_tags[2].split(".")
        )
    ):
        raise ValueError("native wheel must advertise the matching manylinux_2_35 ABI")

    evidence = json.loads((root / "native-build-evidence.json").read_text())
    if any(
        evidence.get(key) != value
        for key, value in {
            "schema_version": 1,
            "mooncake_sha": mooncake_sha,
            "sdk_sha": sdk_sha,
            "platform": f"linux/{arch}",
            "python": "3.12",
        }.items()
    ):
        raise ValueError("native build evidence identity does not match the bundle")
    for check in (
        "wheel_build",
        "native_import",
        "master_version",
        "client_version",
        "libkvcs_link",
    ):
        if evidence.get("checks", {}).get(check) != "passed":
            raise ValueError(f"missing successful native build evidence: {check}")
    observed = evidence.get("observed", {})
    for key, value in {
        "libkvcs_runtime_apt": "0.6.0-1",
        "libkvcs_dev_apt": "0.6.0-1",
        "libkvcs_pkg_config": "0.6.0",
        "native_distribution_version": versions["native_version"],
    }.items():
        if observed.get(key) != value:
            raise ValueError(f"native build observed version mismatch: {key}")
    for key in ("master_version", "client_version"):
        if not isinstance(observed.get(key), str) or not observed[key].strip():
            raise ValueError(f"missing observed service version: {key}")

    payload = PAYLOAD_FILES | set(wheels.values())
    allowed = payload | {"build-manifest.json", "release-manifest.json", "SHA256SUMS"}
    if {p.name for p in root.iterdir()} - allowed or not all(
        (root / name).is_file() for name in payload
    ):
        raise ValueError("unexpected or missing build bundle artifacts")
    return {
        "schema_version": 2,
        "stage": "build",
        "tag": base_tag,
        "image_tag": base_tag + "-" + arch,
        "mooncake_sha": mooncake_sha,
        "sdk_sha": sdk_sha,
        "mooncake_pr": pr,
        **versions,
        "libkvcs_version": "0.6.0",
        "libkvcs_apt_version": "0.6.0-1",
        "platform": f"linux/{arch}",
        "python": "3.12",
        "minimum_glibc": [2, 35],
        **wheels,
        "image": image,
        "observed_versions": observed,
        "files": hashes(root / name for name in payload),
        "verification": {
            "native_build": "passed",
            **NOT_RUN,
            "anonymous_image_pull": "not_run",
        },
    }


def generate_manifest(args):
    root = args.directory
    manifest = inspect_bundle(
        root, args.mooncake_sha, args.sdk_sha, args.mooncake_pr, args.image
    )
    if args.stage == "build":
        if args.digest or args.anonymous_image_pull:
            raise ValueError(
                "build stage cannot contain a self-referential image digest"
            )
        if any(
            (root / name).exists()
            for name in (
                "build-manifest.json",
                "release-manifest.json",
                "SHA256SUMS",
            )
        ):
            raise ValueError("refusing to overwrite an existing build bundle")
        filename = "build-manifest.json"
    else:
        if not args.digest or not re.fullmatch(r"sha256:[0-9a-f]{64}", args.digest):
            raise ValueError(
                "release stage requires a published immutable image digest"
            )
        validate_checksums(root)
        built = json.loads((root / "build-manifest.json").read_text())
        if built != manifest:
            raise ValueError(
                "existing build manifest hashes, markers or identity differ"
            )
        # install.sh reads this filename even inside the image. Only its exact
        # build-stage copy may be replaced, never an already bound release.
        install_manifest = root / "release-manifest.json"
        if (
            not install_manifest.exists()
            or json.loads(install_manifest.read_text()) != built
        ):
            raise ValueError(
                "install manifest differs from the immutable build manifest"
            )
        manifest["stage"] = "release"
        manifest["image_digest"] = args.digest
        manifest["files"] = hashes(
            p
            for p in root.iterdir()
            if p.name not in ("SHA256SUMS", "release-manifest.json")
        )
        manifest["verification"]["anonymous_image_pull"] = (
            "passed" if args.anonymous_image_pull else "not_run"
        )
        filename = "release-manifest.json"
    (root / filename).write_text(json.dumps(manifest, indent=2) + "\n")
    if args.stage == "build":
        (root / "release-manifest.json").write_bytes((root / filename).read_bytes())
    (root / "SHA256SUMS").write_text(
        "".join(
            f"{digest}  {name}\n"
            for name, digest in hashes(
                p for p in root.iterdir() if p.name != "SHA256SUMS"
            ).items()
        )
    )
    return manifest["tag"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--stage", choices=("build", "release"), default="release")
    parser.add_argument("--mooncake-sha", required=True)
    parser.add_argument("--sdk-sha", required=True)
    parser.add_argument("--mooncake-pr", required=True, type=int)
    parser.add_argument("--image", required=True)
    parser.add_argument("--digest")
    parser.add_argument("--anonymous-image-pull", action="store_true")
    args = parser.parse_args()
    try:
        print(generate_manifest(args))
    except (ValueError, OSError, KeyError, zipfile.BadZipFile) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
