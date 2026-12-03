# Mooncake + KVCS

Mooncake Store with KVCS (KVCacheStore) low-level adapter, built from upstream
[kvcache-ai/Mooncake](https://github.com/kvcache-ai/Mooncake) with the KVCS SDK.

## What's in the image

| Binary | Purpose |
|--------|---------|
| `mooncake_master` | Metadata authority (RPC :50051, HTTP :8080, admin :9003) |
| `mooncake_client` | Real client with KVCS low-level adapter (DRAM pool + EFC disk tier) |
| `python3 → mooncake.store` | Python bindings with KVCS support |

## Build

```bash
docker buildx build \
    --build-arg KVCS_VERSION=0.8.0 \
    --build-arg MOONCAKE_REF=main \
    -t ghcr.io/aliyun/kvcs/mooncake:0.8.0 \
    docker/mooncake
```

## Quick start

See [compose/smoke](../compose/) for a complete EFC + Mooncake + vLLM stack.

## Environment variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `MOONCAKE_KVCS_MODE` | unset | `low-level` (node-local EFC) or `standard` (control-plane) |
| `MOONCAKE_KVCS_EFC_SOCKET` | `/var/run/kvcs/efc-grpc.sock` | EFC gRPC socket path |
| `KVCS_SHM_DIR` | unset | Shared memory dir for IOV rings (must match EFC's) |
| `MOONCAKE_KVCS_MAX_VALUE_SIZE` | 4 MiB | Max object size written to KVCS |
