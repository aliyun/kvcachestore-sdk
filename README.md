# KVCacheStore SDK and Docker Images

SDK and docker images for [KVCacheStore](https://www.aliyun.com/product/kvcachestore).

## SDK Downloads

SDK tarballs (`x86_64` / `aarch64`) and Python wheels are attached to each
[GitHub Release](https://github.com/aliyun/kvcachestore-sdk/releases).

## Docker Images

See [BOM builds](bom/) to build and test pinned KVCS, Mooncake, vLLM and SGLang combinations.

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

### Optional GHCR mirror for mainland China

If you have trouble reaching `ghcr.io` from mainland China, you can try the
[Nanjing University GHCR mirror](https://doc.nju.edu.cn/books/e1654).
This is a third-party mirror, not operated by Alibaba Cloud.
Replace `ghcr.io` with `ghcr.nju.edu.cn` and keep the image path and tag unchanged:

```bash
docker pull ghcr.nju.edu.cn/aliyun/kvcs/kvcs-efc:latest
```

## Server packages

DEB and RPM packages are published to the public package repository at
`https://kvcachestore.oss-accelerate.aliyuncs.com`.

Packages: `kvcs-efc`, `kvcs-master`, `kvcs-node-manager`; optional:
`kvcs-ilogtail`, `kvcs-iostat`.

### APT (Debian / Ubuntu)

Import the signing key and configure the repository:

```bash
sudo install -d -m 0755 /etc/apt/keyrings
curl -fsSL https://kvcachestore.oss-accelerate.aliyuncs.com/gpg/kvcachestore-release.asc |
  sudo tee /etc/apt/keyrings/kvcachestore-release.asc >/dev/null
echo "deb [signed-by=/etc/apt/keyrings/kvcachestore-release.asc] https://kvcachestore.oss-accelerate.aliyuncs.com stable main" |
  sudo tee /etc/apt/sources.list.d/kvcachestore.list >/dev/null
```

Install the core packages:

```bash
sudo apt-get update
sudo apt-get install kvcs-efc kvcs-master kvcs-node-manager
```

Install the optional log collection and diagnostics packages when needed:

```bash
sudo apt-get install kvcs-ilogtail kvcs-iostat
```

### YUM / DNF (CentOS / RHEL / AliOS)

Create `/etc/yum.repos.d/kvcachestore.repo`:

```bash
sudo tee /etc/yum.repos.d/kvcachestore.repo >/dev/null <<'EOF'
[kvcachestore]
name=KVCacheStore
baseurl=https://kvcachestore.oss-accelerate.aliyuncs.com
repo_gpgcheck=1
gpgcheck=0
gpgkey=https://kvcachestore.oss-accelerate.aliyuncs.com/gpg/kvcachestore-release.asc
enabled=1
EOF
```

Install the core packages:

```bash
sudo yum -y makecache
sudo yum install kvcs-efc kvcs-master kvcs-node-manager
```

Install the optional packages when needed:

```bash
sudo yum install kvcs-ilogtail kvcs-iostat
```

On systems that only expose DNF, replace `yum` with `dnf`.

### Verify available versions

APT:

```bash
apt-cache madison kvcs-efc
```

YUM / DNF:

```bash
yum --showduplicates list kvcs-efc
# or:
dnf --showduplicates list kvcs-efc
```

## Documentation

- [Build and preview the documentation site](docs/README.md)

## License

Files authored in this repository (Dockerfiles, compose scenarios, scripts, and
documentation) are licensed under the [Apache License 2.0](LICENSE).

The Docker images and server packages contain KVCacheStore server and SDK
binaries from the signed package repository. Those binaries are proprietary and
are licensed under the terms that accompany the packages, not under this
repository's Apache-2.0 license. Base images and third-party packages retain
their upstream licenses.
