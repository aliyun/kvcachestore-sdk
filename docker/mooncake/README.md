# Mooncake + KVCS

Mooncake Store built from upstream [kvcache-ai/Mooncake](https://github.com/kvcache-ai/Mooncake)
with the KVCS SDK linked in. Full CUDA build (GPU transfer engine included),
multi-arch (`amd64` / `arm64`), production-ready.

## How it works

No local Dockerfile: upstream's `docker/mooncake.Dockerfile` pulls in the KVCS
SDK itself through its `WITH_KVCS` build args
([kvcache-ai/Mooncake#6077](https://github.com/kvcache-ai/Mooncake/pull/6077),
merged in `2b0b5087`). `build.sh` clones upstream `main`, passes

- `WITH_KVCS=1`,
- `KVCS_SDK_VERSION` and `KVCS_SDK_URL` (from `VERSION`),
- `KVCS_SDK_SHA256`,

then checks that the image really contains
`/opt/kvcs-sdk/lib/libkvcs.so.<VERSION>`. A ref without `WITH_KVCS` support
fails fast instead of producing an SDK-less image.

The SDK integration is untouched; the only local edits are build-context
hygiene: `.git` is excluded from the context (its clone-specific metadata
would defeat layer caching) and submodules are prepared on the host instead of
inside the build.

## Build

```bash
# defaults: MOONCAKE_REF=main, KVCS_VERSION=$(cat VERSION)
bash docker/mooncake/build.sh

# pin another ref (branch/tag/commit), or test a fork
MOONCAKE_REF=2b0b5087 bash docker/mooncake/build.sh
MOONCAKE_REPO=https://github.com/<your-fork>/Mooncake.git MOONCAKE_REF=<sha> \
  bash docker/mooncake/build.sh
```

The default ref is upstream `main`, so scheduled and dispatch builds track
Mooncake directly; pin a commit or tag (`MOONCAKE_REF=<sha>`) for reproducible
release builds.

`KVCS_SDK_SHA256` is required when `KVCS_VERSION` is not `0.8.0`.
Set `SKIP_IMAGE_VERIFY=1` to skip the in-image SDK check.

## What's in the image

| Artifact | Purpose |
|----------|---------|
| `mooncake_master` | Metadata authority (RPC :50051, HTTP :8080, admin :9003) |
| `mooncake_client` | Real client with KVCS low-level adapter |
| Python bindings | `from mooncake.store import MooncakeDistributedStore` |
| `libkvcs.so` | KVCS SDK runtime library in `/opt/kvcs-sdk/lib` |

## KVCS environment variables (runtime)

| Variable | Default | Purpose |
|----------|---------|---------|
| `MOONCAKE_KVCS_MODE` | unset | `low-level` (node-local EFC) or `standard` (control-plane) |
| `MOONCAKE_KVCS_EFC_SOCKET` | `/var/run/kvcs/efc-grpc.sock` | EFC gRPC socket path |
| `KVCS_SHM_DIR` | unset | Shared memory dir for IOV rings (must match EFC's) |
| `MOONCAKE_KVCS_MAX_VALUE_SIZE` | 4 MiB | Max object size written to KVCS |
