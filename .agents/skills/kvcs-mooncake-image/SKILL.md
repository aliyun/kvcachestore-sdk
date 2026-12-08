---
name: kvcs-mooncake-image
description: Build the Mooncake Docker image (upstream Mooncake + libkvcs SDK) and publish it to GHCR. Use when the user asks to build or publish a mooncake docker image, dispatch mooncake-images.yml, choose kvcs-sdk-version / mooncake-ref / tag inputs, or verify the published image.
---

# Build the Mooncake Docker Image

Mooncake images are built from **upstream Mooncake source** with the KVCS SDK
installed from the official apt repository, then published to
`ghcr.io/aliyun/kvcs/mooncake`. This repo has no Mooncake Dockerfile of its
own: `docker/mooncake/build.sh` clones upstream and passes `WITH_KVCS=1` and
`KVCS_VERSION` to upstream's `docker/mooncake.Dockerfile`, which installs
`libkvcs-dev` (builder) / `libkvcs` (runtime).

Mooncake version and SDK version are independent axes: `mooncake-ref` picks
the Mooncake code, `kvcs-sdk-version` picks the `libkvcs` apt package. One
ref can produce images with multiple SDK versions.

## Manual publish (main path)

```bash
gh workflow run mooncake-images.yml -R aliyun/kvcachestore-sdk --ref main \
  -f mooncake-ref=<ref> \
  -f kvcs-sdk-version=<libkvcs-version> \
  -f tag=<image-tag>
gh run watch <run-id> -R aliyun/kvcachestore-sdk
```

Inputs:

| Input | Meaning | Notes |
|---|---|---|
| `mooncake-ref` | upstream Mooncake ref; empty = `main` | Only refs in kvcache-ai/Mooncake; commits need the full 40-char SHA |
| `kvcs-sdk-version` | `libkvcs` apt version; empty = latest in manifest | Must exist in the apt repo manifest |
| `tag` | published tag, default = SDK version | Setting it skips `:latest` (test-build guard) |
| `push-latest` | also push `:latest` | Only when `tag` is empty |

Choosing `mooncake-ref`:

| Content | `mooncake-ref` |
|---|---|
| upstream main | empty or `main` |
| a release tag | `v0.3.14` |
| a commit | full 40-char SHA (`f78aa45f3ffb...`); abbreviated SHAs fail with `couldn't find remote ref` |
| a fork branch | not valid — the repo is fixed to upstream. Use `refs/pull/<N>/head` if that branch has an upstream PR, else push the PR first |

## Local build

```bash
# upstream main + latest libkvcs
bash docker/mooncake/build.sh

# pinned versions (commit ref must be a full SHA)
MOONCAKE_REF=<full-sha> KVCS_VERSION=0.6.0 bash docker/mooncake/build.sh

# validate ref/version resolution without building
MOONCAKE_DRY_RUN=1 bash docker/mooncake/build.sh
```

## Verify the published image

```bash
regctl image manifest ghcr.io/aliyun/kvcs/mooncake:<tag> \
  --format '{{range .Manifests}}{{.Platform.OS}}/{{.Platform.Architecture}} {{end}}'
# expect: linux/amd64 linux/arm64 only (no unknown/unknown entries)

docker run --rm --platform linux/amd64 --entrypoint bash \
  ghcr.io/aliyun/kvcs/mooncake:<tag> -c '
set -euo pipefail
dpkg-query -W -f "${Version}\n" libkvcs
python -c "import mooncake"
so="$(ls /usr/local/lib/python3*/dist-packages/mooncake/_store*.so | head -n1)"
ldd "$so" | grep libkvcs
'
```

`ldd` showing `libkvcs-<hash>.so.<version>` under
`mooncake_transfer_engine.libs` is correct — auditwheel renames bundled
libraries; match the prefix.

## libkvcs versions

```bash
curl -fsSL https://kvcachestore.oss-cn-hangzhou.aliyuncs.com/repo/manifest.json |
  python3 -c 'import json,sys; print(sorted({p["version"] for p in json.load(sys.stdin)["packages"] if p["name"]=="libkvcs" and p["format"]=="deb"}))'
```

## Tag semantics

- `<mooncakever>-kvcs<libkvcsver>`: release (`0.3.14-kvcs0.6.0`)
- `mainline`: daily schedule, upstream main + latest libkvcs
- `latest`: only moved by explicit opt-in
- `kvcs-<sha>`: test build convention

## Pipeline

meta resolves version/tags → per-arch builds on self-hosted runners
(clone → `docker buildx build --load --provenance=false` → push per-arch tag
→ smoke: `dpkg-query` + `import mooncake` + `ldd grep libkvcs`) → manifest
merge. Expect amd64 ~9 min and arm64 ~13 min warm; SDK-layer changes rebuild
from scratch and are slower.

## Common failures

| Symptom | Cause | Fix |
|---|---|---|
| `couldn't find remote ref` | ref not in upstream repo (fork branch or abbreviated SHA) | `refs/pull/<N>/head` or full SHA |
| apt install of libkvcs fails | `kvcs-sdk-version` does not exist | pick a version from the manifest |
| `unknown/unknown` entries in index | provenance attestations | build.sh already passes `--provenance=false` |
| `:latest` changed unexpectedly | dispatch without `tag` | always set `tag` for test builds |
| job log `BlobNotFound` | runner died before log upload | check runner host (often disk full) |
