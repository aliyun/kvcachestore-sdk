# Mooncake + KVCS

Mooncake Store built from upstream [kvcache-ai/Mooncake](https://github.com/kvcache-ai/Mooncake)
with the KVCS SDK linked in. Full CUDA build (GPU transfer engine included),
multi-arch (`amd64` / `arm64`).

## How it works

No local Dockerfile and no vendored build logic. Upstream's
`docker/mooncake.Dockerfile` installs the SDK from the official signed KVCS
apt repository behind its `WITH_KVCS` / `KVCS_VERSION` build args
([kvcache-ai/Mooncake#6077](https://github.com/kvcache-ai/Mooncake/pull/6077),
merged in `2b0b5087`). `build.sh`:

1. clones upstream Mooncake (default `main`),
2. resolves `KVCS_VERSION` from the apt repository manifest when not pinned
   (latest published `libkvcs`),
3. builds with `WITH_KVCS=1`,
4. verifies the image contains that `libkvcs` version and that the Python
   bindings link it.

Published GHCR tags follow the `libkvcs` version, not this repo's `VERSION`
file. SDK integrity is the apt repository's GPG signature; there is no
separate checksum table to maintain.

## Build

```bash
# defaults: MOONCAKE_REF=main, KVCS_VERSION=latest libkvcs in the apt repo
bash docker/mooncake/build.sh

# pin a specific ref and SDK version (commit pins need the full 40-char SHA)
MOONCAKE_REF=2b0b5087ce9f5d04487617b4b2d24bd0bdcc3411 KVCS_VERSION=0.6.0 bash docker/mooncake/build.sh

# test a fork
MOONCAKE_REPO=https://github.com/<your-fork>/Mooncake.git MOONCAKE_REF=<sha> \
  bash docker/mooncake/build.sh
```

## What's in the image

| Artifact | Purpose |
|----------|---------|
| `mooncake_master` | Metadata authority (RPC :50051, HTTP :8080, admin :9003) |
| `mooncake_client` | Real client with KVCS low-level adapter |
| Python bindings | `from mooncake.store import MooncakeDistributedStore` |
| `libkvcs.so` | KVCS SDK runtime library from the official apt package |

## KVCS environment variables (runtime)

| Variable | Default | Purpose |
|----------|---------|---------|
| `MOONCAKE_KVCS_MODE` | unset | `low-level` (node-local EFC) or `standard` (control-plane) |
| `MOONCAKE_KVCS_EFC_SOCKET` | `/var/run/kvcs/efc-grpc.sock` | EFC gRPC socket path |
| `KVCS_SHM_DIR` | unset | Shared memory dir for IOV rings (must match EFC's) |
| `MOONCAKE_KVCS_MAX_VALUE_SIZE` | 4 MiB | Max object size written to KVCS |

## Manual publish

The `mooncake-images` workflow (manual dispatch + daily `mainline` rebuild)
builds and pushes `ghcr.io/<owner>/kvcs/mooncake`. Dispatch inputs:

| Input | Meaning |
|-------|---------|
| `kvcs-sdk-version` | `libkvcs` apt version to install; empty = latest published |
| `tag` | Published tag, default `kvcs-sdk-version`; setting it also skips `:latest` (test builds) |
| `push-latest` | Also push `:latest`; only used when `tag` is empty |
| `mooncake-ref` | Upstream Mooncake ref to build; default `main` |

Example: publish a test build of a specific upstream commit without touching
`:latest`:

```bash
gh workflow run mooncake-images.yml -f mooncake-ref=<sha> -f tag=kvcs-<sha>
```
