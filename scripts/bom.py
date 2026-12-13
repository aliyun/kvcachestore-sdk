"""Resolve BOM recipes and lock the exact multi-platform images they produce."""

import argparse
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import yaml

REGISTRY = "ghcr.io/aliyun/kvcs"
ARCHES = ("amd64", "arm64")
IMAGES = {
    "kvcs": ("kvcs-efc", "kvcs-master", "kvcs-node-manager", "kvcs-sdk-client"),
    "mooncake": ("mooncake",),
    "sglang": ("sglang",),
    "vllm": ("vllm",),
}
SHA = r"[0-9a-f]{40}"
DIGEST = r"sha256:[0-9a-f]{64}"
VERSION = r"\d+\.\d+\.\d+([.~-][\w.-]+)?"
TAG = r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}"
FIELDS = {
    "kvcs": {"version": VERSION},
    "mooncake": {"ref": SHA, "kvcs-sdk-version": VERSION},
    "sglang": {"base-image": rf"docker\.io/lmsysorg/sglang:{TAG}@{DIGEST}"},
    "vllm": {
        "base-image": rf"docker\.io/vllm/vllm-openai:{TAG}@{DIGEST}",
        "ref": SHA,
        "mooncake-wheel-version": VERSION,
    },
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def load(path):
    data = yaml.safe_load(path.read_text())
    require(isinstance(data, dict), f"Expected mapping in {path}")
    return data


def recipes(name):
    require(re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,47}", name), "Invalid BOM name")
    root = Path("bom") / name
    inputs = load(root / "bom.yaml")
    require(inputs.keys() == IMAGES.keys(), f"Expected components {list(IMAGES)}")
    for component, fields in FIELDS.items():
        args = inputs[component]
        if "ref" in fields and isinstance(args, dict):
            # PR numbers are documentation only. Keep them out of builds and recipe hashes.
            args.pop("pr", None)
        require(
            isinstance(args, dict) and not args.keys() - fields.keys(), f"Unexpected fields in {component}"
        )
        for key, pattern in fields.items():
            if key == "mooncake-wheel-version" and key not in args:
                continue
            value = args.get(key)
            require(
                isinstance(value, str) and re.fullmatch(pattern, value),
                f"Missing or invalid {component}.{key}",
            )
        require((root / component / "build.sh").is_file(), f"Missing {component}/build.sh")
        if "base-image" in fields:
            require((root / component / "Dockerfile").is_file(), f"Missing {component}/Dockerfile")
    return root, inputs


def fingerprint(root, component, args):
    h = hashlib.sha256(json.dumps(args, sort_keys=True).encode())
    for path in sorted((root / component).rglob("*")):
        if path.is_file():
            h.update(str(path.relative_to(root)).encode())
            h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def check_lock(root, inputs, lock, skip=()):
    require(set(lock) == {"verification", *IMAGES}, "Incomplete lock file")
    state = lock["verification"]
    require(
        state == "pending" or (isinstance(state, str) and state.startswith("https://")),
        "Expected pending or a verification report URL",
    )
    for component, images in IMAGES.items():
        if component in skip:
            continue
        record = lock[component]
        require(
            record["recipe-sha256"] == fingerprint(root, component, inputs[component]),
            f"Stale lock for {component}, rebuild this component",
        )
        require(
            re.fullmatch(SHA, record["workflow-sha"]) and int(record["run"]) > 0,
            f"Missing build provenance for {component}",
        )
        refs = record["images"]
        require(len(refs) == len(images), f"Missing images for {component}")
        for image, ref in zip(images, refs):
            require(
                re.fullmatch(rf"{re.escape(REGISTRY)}/{image}:{TAG}@{DIGEST}", ref),
                f"Invalid locked image for {image}",
            )


def merge(image, tag, digests):
    repo = f"{REGISTRY}/{image}"
    target = f"{repo}:{tag}"
    cmd = ["docker", "buildx", "imagetools"]
    subprocess.run(
        [*cmd, "create", "--tag", target, *(f"{repo}@{digest}" for digest in digests.values())], check=True
    )
    index = json.loads(subprocess.check_output([*cmd, "inspect", target, "--format", "{{json .Manifest}}"]))
    actual = sorted(
        (m["platform"]["os"], m["platform"]["architecture"], m["digest"]) for m in index["manifests"]
    )
    expected = sorted(("linux", a, d) for a, d in digests.items())
    require(actual == expected and re.fullmatch(DIGEST, index["digest"]), f"Unexpected manifest for {target}")
    return f"{target}@{index['digest']}"


def publish(root, inputs, lock, selected, directory):
    run = int(os.environ["GITHUB_RUN_ID"])
    tag = f"bom-{root.name}-{run}-{int(os.environ['GITHUB_RUN_ATTEMPT'])}"
    sha = os.environ["GITHUB_SHA"]
    require(re.fullmatch(SHA, sha), "Invalid workflow commit")
    digests = {}
    for component in selected:
        for image in IMAGES[component]:
            pair = {a: (directory / f"{image}-{a}.digest").read_text().strip() for a in ARCHES}
            require(
                len(set(pair.values())) == 2 and all(re.fullmatch(DIGEST, d) for d in pair.values()),
                f"Invalid native digests for {image}",
            )
            digests[image] = pair
    lock["verification"] = "pending"
    for component in selected:
        lock[component] = {
            "recipe-sha256": fingerprint(root, component, inputs[component]),
            "workflow-sha": sha,
            "run": run,
            "images": [merge(i, tag, digests[i]) for i in IMAGES[component]],
        }
    check_lock(root, inputs, lock)
    temp = root / "bom.lock.yaml.tmp"
    temp.write_text(yaml.safe_dump(lock, sort_keys=False, width=160))
    temp.replace(root / "bom.lock.yaml")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["plan", "publish", "check", "env"])
    parser.add_argument("bom")
    parser.add_argument("component", choices=[*IMAGES, "all"], nargs="?", default="all")
    parser.add_argument("--digests", type=Path, default=Path("image-digests"))
    args = parser.parse_args()
    root, inputs = recipes(args.bom)
    selected = list(IMAGES) if args.component == "all" else [args.component]
    if args.action == "plan":
        print(
            json.dumps(
                [{"component": c, "image": i, "inputs": inputs[c]} for c in selected for i in IMAGES[c]]
            )
        )
        return
    if args.action == "publish" and args.component == "all":
        lock = {}
    else:
        lock = load(root / "bom.lock.yaml")
        check_lock(root, inputs, lock, selected if args.action == "publish" else ())
    if args.action == "publish":
        publish(root, inputs, lock, selected, args.digests)
    elif args.action == "env":
        for c in selected:
            for i, ref in zip(IMAGES[c], lock[c]["images"]):
                print(f"{i.upper().replace('-', '_')}_IMAGE={ref}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, yaml.YAMLError) as exc:
        raise SystemExit(f"BOM error: {exc}") from exc
