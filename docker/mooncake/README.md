# Mooncake + KVCS

Mooncake Store built from upstream [kvcache-ai/Mooncake](https://github.com/kvcache-ai/Mooncake)
with the KVCS SDK linked in. Full CUDA build (GPU transfer engine included),
multi-arch (`amd64` / `arm64`), production-ready.

## How it works

`build.sh` clones upstream Mooncake (`MOONCAKE_REF`, default `v0.3.14`) and
picks the KVCS integration path based on what the pinned ref supports:

- **native** — the Dockerfile declares `ARG WITH_KVCS` ([kvcache-ai/Mooncake#6077](https://github.com/kvcache-ai/Mooncake/pull/6077)).
  Upstream downloads and verifies the SDK itself; `build.sh` only passes
  `WITH_KVCS=1`, `KVCS_SDK_VERSION`, `KVCS_SDK_URL` and `KVCS_SDK_SHA256`.
- **patch** — older refs without that support. `build.sh` downloads and verifies
  the SDK, then patches upstream's `docker/mooncake.Dockerfile`:
  - injects `ENV PKG_CONFIG_PATH=/workspace/kvcs-sdk/sdk/C` in the builder stage,
  - copies `libkvcs.so` into `/usr/local/lib` in the runtime stage.

Both modes also patch `.dockerignore` (exclude `.git`) and `dependencies.sh`
(skip re-initializing submodules that are already checked out).

After the build, the image is checked for `libkvcs.so.<KVCS_VERSION>` — under
`/opt/kvcs-sdk/lib` in native mode or `/usr/local/lib` in patch mode — so a
build that silently ignores the KVCS arguments fails loudly.

## Build

```bash
# defaults: MOONCAKE_REF=v0.3.14, KVCS_VERSION=$(cat VERSION)
bash docker/mooncake/build.sh

# pin a specific Mooncake branch/tag/commit
MOONCAKE_REF=main bash docker/mooncake/build.sh
MOONCAKE_REF=7c22adb0d2c1616e3cfefb2dc6bf01c23c3df768 bash docker/mooncake/build.sh

# build from a fork, e.g. to test upstream changes before they land
MOONCAKE_REPO=https://github.com/<your-fork>/Mooncake.git MOONCAKE_REF=<sha> \
  bash docker/mooncake/build.sh
```

`KVCS_SDK_SHA256` is required when `KVCS_VERSION` is not `0.8.0`.
Set `SKIP_IMAGE_VERIFY=1` to skip the in-image SDK check.

## What's in the image

| Artifact | Purpose |
|----------|---------|
| `mooncake_master` | Metadata authority (RPC :50051, HTTP :8080, admin :9003) |
| `mooncake_client` | Real client with KVCS low-level adapter |
| Python bindings | `from mooncake.store import MooncakeDistributedStore` |
| `libkvcs.so` | KVCS SDK runtime library (`/opt/kvcs-sdk/lib` native, `/usr/local/lib` patch) |

## KVCS environment variables (runtime)

| Variable | Default | Purpose |
|----------|---------|---------|
| `MOONCAKE_KVCS_MODE` | unset | `low-level` (node-local EFC) or `standard` (control-plane) |
| `MOONCAKE_KVCS_EFC_SOCKET` | `/var/run/kvcs/efc-grpc.sock` | EFC gRPC socket path |
| `KVCS_SHM_DIR` | unset | Shared memory dir for IOV rings (must match EFC's) |
| `MOONCAKE_KVCS_MAX_VALUE_SIZE` | 4 MiB | Max object size written to KVCS |
