# KVCacheStore SDK and Docker Images

SDK and docker images for [KVCacheStore](https://www.aliyun.com/product/kvcachestore).

## SDK Downloads

SDK tarballs (`x86_64` / `aarch64`) and Python wheels are attached to each
[GitHub Release](https://github.com/aliyun/kvcachestore-sdk/releases).

## Docker Images

Images are published under `ghcr.io/aliyun/kvcs`:

| Image | Purpose |
|-------|---------|
| [`kvcs-efc`](https://github.com/aliyun/kvcachestore-sdk/pkgs/container/kvcs%2Fkvcs-efc) | EFC data-plane sidecar |
| [`kvcs-master`](https://github.com/aliyun/kvcachestore-sdk/pkgs/container/kvcs%2Fkvcs-master) | control-plane master |
| [`kvcs-node-manager`](https://github.com/aliyun/kvcachestore-sdk/pkgs/container/kvcs%2Fkvcs-node-manager) | node manager |
| [`kvcs-sdk-client`](https://github.com/aliyun/kvcachestore-sdk/pkgs/container/kvcs%2Fkvcs-sdk-client) | SDK client container |
| [`mooncake`](https://github.com/aliyun/kvcachestore-sdk/pkgs/container/kvcs%2Fmooncake) | Mooncake Store with the KVCS adapter |

Pull with a release tag (for example, `0.8.0`) or `latest`:

```bash
docker pull ghcr.io/aliyun/kvcs/kvcs-efc:latest
```

## Server Packages

- [DEB/RPM usage](docs/server-packages.md)

## License

Files authored in this repository (Dockerfiles, compose scenarios, scripts, and
documentation) are licensed under the [Apache License 2.0](LICENSE).

The Docker images built here also contain KVCacheStore server and SDK binaries
from the signed package repository. Those binaries are proprietary and are
licensed under the terms that accompany the packages, not under this
repository's Apache-2.0 license. Base images and third-party packages retain
their upstream licenses.
