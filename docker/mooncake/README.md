# Mooncake + KVCS

Mooncake Store built from upstream [kvcache-ai/Mooncake](https://github.com/kvcache-ai/Mooncake)
with the KVCS SDK linked in. Full CUDA build (GPU transfer engine included), production-ready.

## How it works

No Dockerfile copy. `build.sh` clones upstream, drops the SDK into the source
tree, injects one `ENV PKG_CONFIG_PATH` line, and builds with upstream's own
`docker/mooncake.Dockerfile`. Upstream build changes are picked up automatically.

```
build.sh
  ├── git clone kvcache-ai/Mooncake (upstream, --depth 1)
  ├── download KVCS SDK → kvcs-sdk/sdk/
  ├── sed: +1 ENV line in upstream's Dockerfile
  └── docker build -f upstream's Dockerfile
```

## Build

```bash
# defaults: MOONCAKE_REF=main, KVCS_VERSION=0.8.0, IMAGE_NAME=mooncake-kvcs
bash docker/mooncake/build.sh

# pin a specific Mooncake tag
MOONCAKE_REF=v0.3.14 bash docker/mooncake/build.sh
```

## What's in the image

| Artifact | Purpose |
|----------|---------|
| `mooncake_master` | Metadata authority (RPC :50051, HTTP :8080, admin :9003) |
| `mooncake_client` | Real client with KVCS low-level adapter |
| Python bindings | `from mooncake.store import MooncakeDistributedStore` |

## KVCS environment variables (runtime)

| Variable | Default | Purpose |
|----------|---------|---------|
| `MOONCAKE_KVCS_MODE` | unset | `low-level` (node-local EFC) or `standard` (control-plane) |
| `MOONCAKE_KVCS_EFC_SOCKET` | `/var/run/kvcs/efc-grpc.sock` | EFC gRPC socket path |
| `KVCS_SHM_DIR` | unset | Shared memory dir for IOV rings (must match EFC's) |
| `MOONCAKE_KVCS_MAX_VALUE_SIZE` | 4 MiB | Max object size written to KVCS |
