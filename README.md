# KVCacheStore SDK and Docker Images

SDK and docker images for [KVCacheStore](https://www.aliyun.com/product/kvcachestore).

## SDK Downloads

SDK tarballs (`x86_64` / `aarch64`) and Python wheels are attached to each
[GitHub Release](https://github.com/aliyun/kvcachestore-sdk/releases).

## Server Docker Images

- [ghcr.io/aliyun/kvcs](https://github.com/aliyun/kvcachestore-sdk/pkgs/container/kvcs%2Fkvcs-efc)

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
