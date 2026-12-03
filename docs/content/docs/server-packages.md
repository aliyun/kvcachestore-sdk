---
title: "Server packages"
description: "Install KVCacheStore server packages from the public package repository."
icon: "inventory_2"
weight: 100
toc: true
---


KVCacheStore publishes DEB and RPM server packages to the public package repository at `https://kvcachestore.oss-accelerate.aliyuncs.com`.

Packages: `kvcs-efc`, `kvcs-master`, `kvcs-node-manager`; optional: `kvcs-ilogtail`, `kvcs-iostat`.

## APT (Debian / Ubuntu)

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

## YUM / DNF (CentOS / RHEL / AliOS)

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

## Verify available versions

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

## License

The server packages are proprietary and are not covered by this repository's
[Apache-2.0](https://github.com/aliyun/kvcachestore-sdk/blob/main/LICENSE) license; the repository license applies only to its
own packaging files and documentation.
