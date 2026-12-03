# Mooncake + KVCS

Mooncake Store built from upstream [kvcache-ai/Mooncake](https://github.com/kvcache-ai/Mooncake)
with the KVCS SDK linked in. Full CUDA build (GPU transfer engine included),
multi-arch (`amd64` / `arm64`), production-ready.

## How it works

No Dockerfile copy. `build.sh`:

1. clones upstream Mooncake (`MOONCAKE_REF`, default `v0.3.14`),
2. downloads the KVCS SDK and verifies its SHA-256,
3. patches upstream's `docker/mooncake.Dockerfile`:
   - injects `ENV PKG_CONFIG_PATH=/workspace/kvcs-sdk/sdk/C` in the builder stage,
   - copies `libkvcs.so` into `/usr/local/lib` in the runtime stage,
4. builds with upstream's own Dockerfile.

## Build

```bash
# defaults: MOONCAKE_REF=v0.3.14, KVCS_VERSION=$(cat VERSION)
bash docker/mooncake/build.sh

# pin a specific Mooncake branch/tag/commit
MOONCAKE_REF=main bash docker/mooncake/build.sh
MOONCAKE_REF=7c22adb0d2c1616e3cfefb2dc6bf01c23c3df768 bash docker/mooncake/build.sh
```

`KVCS_SDK_SHA256` is required when `KVCS_VERSION` is not `0.8.0`.

## What's in the image

| Artifact | Purpose |
|----------|---------|
| `mooncake_master` | Metadata authority (RPC :50051, HTTP :8080, admin :9003) |
| `mooncake_client` | Real client with KVCS low-level adapter |
| Python bindings | `from mooncake.store import MooncakeDistributedStore` |
| `libkvcs.so` | KVCS SDK runtime library in `/usr/local/lib` |

## KVCS environment variables (runtime)

| Variable | Default | Purpose |
|----------|---------|---------|
| `MOONCAKE_KVCS_MODE` | unset | `low-level` (node-local EFC) or `standard` (control-plane) |
| `MOONCAKE_KVCS_EFC_SOCKET` | `/var/run/kvcs/efc-grpc.sock` | EFC gRPC socket path |
| `KVCS_SHM_DIR` | unset | Shared memory dir for IOV rings (must match EFC's) |
| `MOONCAKE_KVCS_MAX_VALUE_SIZE` | 4 MiB | Max object size written to KVCS |
