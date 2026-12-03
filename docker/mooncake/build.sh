#!/bin/bash
# Build Mooncake with KVCS SDK using upstream's original Dockerfile.
#
# No Dockerfile copy — clones kvcache-ai/Mooncake, drops the SDK into the
# source tree, injects one ENV line, and builds with upstream's own build.
# Upstream changes are picked up automatically on every run.
#
# Usage:
#   bash docker/mooncake/build.sh
#
# Environment:
#   MOONCAKE_REF   branch/tag/commit (default: main)
#   KVCS_VERSION   SDK version (default: 0.8.0)
#   IMAGE_NAME     output image tag (default: mooncake-kvcs)
#   BUILD_JOBS     parallel jobs (default: nproc)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

MOONCAKE_REF="${MOONCAKE_REF:-main}"
KVCS_VERSION="${KVCS_VERSION:-0.8.0}"
IMAGE_NAME="${IMAGE_NAME:-mooncake-kvcs}"
BUILD_JOBS="${BUILD_JOBS:-$(nproc)}"
KVCS_REPO_URL="https://kvcachestore.oss-accelerate.aliyuncs.com"
MOONCAKE_REPO="https://github.com/kvcache-ai/Mooncake.git"
WORKDIR=$(mktemp -d /tmp/mooncake-build.XXXXXX)
trap 'rm -rf "$WORKDIR"' EXIT

echo ">> Cloning Mooncake (${MOONCAKE_REF})..."
git clone --depth 1 --branch "${MOONCAKE_REF}" "${MOONCAKE_REPO}" "${WORKDIR}/mooncake"
cd "${WORKDIR}/mooncake"
git submodule update --init

echo ">> Downloading KVCS SDK ${KVCS_VERSION}..."
arch="$(uname -m)"
case "$arch" in
    x86_64)  sdk_tag="x86_64" ;;
    aarch64) sdk_tag="aarch64" ;;
    *)       echo "ERROR: unsupported arch: $arch" >&2; exit 1 ;;
esac
mkdir -p kvcs-sdk
wget -q "${KVCS_REPO_URL}/sdk/kvcs-sdk-${KVCS_VERSION}-${sdk_tag}.tar.gz" -O /tmp/kvcs-sdk.tar.gz
tar xzf /tmp/kvcs-sdk.tar.gz -C kvcs-sdk
mv "kvcs-sdk/kvcs-sdk-${KVCS_VERSION}" kvcs-sdk/sdk
rm -f /tmp/kvcs-sdk.tar.gz

echo ">> Injecting PKG_CONFIG_PATH into upstream Dockerfile..."
# Single-line injection: cmake's pkg_check_modules("kvcs>=0.6.0") auto-detects the SDK
sed -i '/^RUN bash dependencies.sh$/a ENV PKG_CONFIG_PATH=/workspace/kvcs-sdk/sdk/C' \
    docker/mooncake.Dockerfile

# Fail-fast check: verify the injection landed
grep -q 'PKG_CONFIG_PATH=/workspace/kvcs-sdk/sdk/C' docker/mooncake.Dockerfile \
    || { echo "ERROR: sed injection failed — upstream Dockerfile structure changed?" >&2; exit 1; }

echo ">> Building with upstream Dockerfile (full CUDA, jobs=${BUILD_JOBS})..."
# Always use upstream's full CUDA build — production-ready with GPU transfer
# engine (RDMA/NVLink). The runtime image is CUDA runtime (not devel), so it
# also runs on CPU-only hosts for master/client/metadata use cases.
docker build \
    -f docker/mooncake.Dockerfile \
    --build-arg "BUILD_JOBS=${BUILD_JOBS}" \
    -t "${IMAGE_NAME}" \
    .

echo ">> Done: ${IMAGE_NAME}"
docker images "${IMAGE_NAME}" --format "table {{.Repository}}:{{.Tag}}\t{{.Size}}\t{{.CreatedAt}}"
