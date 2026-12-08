---
name: kvcs-mooncake-image
description: Build and publish the Mooncake Docker image (upstream Mooncake + libkvcs SDK) to GHCR. Use when dispatching mooncake-images.yml or running docker/mooncake/build.sh.
---

# Build the Mooncake Docker Image

`docker/mooncake/build.sh` clones upstream Mooncake and builds its
`docker/mooncake.Dockerfile` with `WITH_KVCS=1` + `KVCS_VERSION`; the SDK
comes from the official apt repo. Output: `ghcr.io/aliyun/kvcs/mooncake`.
Mooncake ref and libkvcs version are independent inputs.

## Publish

```bash
gh workflow run mooncake-images.yml -R aliyun/kvcachestore-sdk --ref main \
  -f mooncake-ref=<ref> -f kvcs-sdk-version=<v> -f tag=<tag>
```

- `mooncake-ref`: upstream ref only. Empty/`main`, tag (`v0.3.14`), full
  40-char SHA, or `refs/pull/<N>/head` for a fork branch with an upstream PR.
  Fork branch names and abbreviated SHAs fail with `couldn't find remote ref`.
- `kvcs-sdk-version`: empty = latest libkvcs in the apt manifest
  (`curl https://kvcachestore.oss-cn-hangzhou.aliyuncs.com/repo/manifest.json`).
- `tag`: default = SDK version. Setting it skips `:latest` — always set it
  for test builds.

## Local build

```bash
MOONCAKE_REF=<full-sha> KVCS_VERSION=0.6.0 bash docker/mooncake/build.sh
MOONCAKE_DRY_RUN=1 bash docker/mooncake/build.sh   # resolve only, no build
```

## Verify

```bash
regctl image manifest ghcr.io/aliyun/kvcs/mooncake:<tag> \
  --format '{{range .Manifests}}{{.Platform.OS}}/{{.Platform.Architecture}} {{end}}'

docker run --rm --platform linux/amd64 --entrypoint bash \
  ghcr.io/aliyun/kvcs/mooncake:<tag> -c '
dpkg-query -W libkvcs
python -c "import mooncake"
ls /usr/local/lib/python3*/dist-packages/mooncake/_store*.so | head -1 | xargs ldd | grep libkvcs'
```

Index should contain only `linux/amd64 linux/arm64`. `ldd` output
`libkvcs-<hash>.so.<version>` is correct (auditwheel rename).

## Tags

- `<mooncakever>-kvcs<libkvcsver>` — release
- `mainline` — daily, upstream main + latest libkvcs
- `kvcs-<sha>` — test convention
