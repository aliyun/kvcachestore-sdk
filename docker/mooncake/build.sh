#!/bin/bash
# Build Mooncake with the KVCS SDK using upstream's own Dockerfile.
#
# Upstream (kvcache-ai/Mooncake#6077, merged into main) handles the SDK behind
# WITH_KVCS build args. This script clones upstream main by default, passes the
# args and verifies the SDK actually ended up in the image.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

MOONCAKE_REPO="${MOONCAKE_REPO:-https://github.com/kvcache-ai/Mooncake.git}"
MOONCAKE_REF="${MOONCAKE_REF:-main}"
KVCS_VERSION="${KVCS_VERSION:-$(tr -d '[:space:]' < "${REPO_ROOT}/VERSION")}"
IMAGE_NAME="${IMAGE_NAME:-mooncake-kvcs}"
BUILD_JOBS="${BUILD_JOBS:-$(python3 -c 'import os; print(os.cpu_count() or 2)')}"
KVCS_REPO_URL="https://kvcachestore.oss-accelerate.aliyuncs.com"

case "$MOONCAKE_REF" in
  ''|*[!0-9a-zA-Z._/+~-]*)
    echo "ERROR: invalid MOONCAKE_REF: ${MOONCAKE_REF}" >&2
    exit 2
    ;;
esac
case "$KVCS_VERSION" in
  ''|*[!0-9a-zA-Z._~-]*)
    echo "ERROR: invalid KVCS_VERSION: ${KVCS_VERSION}" >&2
    exit 2
    ;;
esac
case "$MOONCAKE_REPO" in
  https://*|http://*|git@*|/*) ;;
  *)
    echo "ERROR: invalid MOONCAKE_REPO: ${MOONCAKE_REPO}" >&2
    exit 2
    ;;
esac

arch="$(uname -m)"
case "$arch" in
  x86_64)  sdk_tag="x86_64"; cache_arch="amd64" ;;
  aarch64) sdk_tag="aarch64"; cache_arch="arm64" ;;
  *)       echo "ERROR: unsupported arch: $arch" >&2; exit 1 ;;
esac

case "${KVCS_VERSION}:${arch}" in
  0.8.0:x86_64)
    KVCS_SDK_SHA256="${KVCS_SDK_SHA256:-8f503c09e55f127e33396dd78ea3d90d7a7d04a0c418c8fe633ae5bc3cf698df}"
    ;;
  0.8.0:aarch64)
    KVCS_SDK_SHA256="${KVCS_SDK_SHA256:-1c452e0f29cc64f8ea5a03458adc588e73c724ad93ea9f5ac6359397407f867b}"
    ;;
  *)
    if [ -z "${KVCS_SDK_SHA256:-}" ]; then
      echo "ERROR: KVCS_SDK_SHA256 is required for KVCS_VERSION=${KVCS_VERSION} (${arch})" >&2
      exit 2
    fi
    ;;
esac
KVCS_SDK_URL="${KVCS_REPO_URL}/sdk/kvcs-sdk-${KVCS_VERSION}-${sdk_tag}.tar.gz"

WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/mooncake-build.XXXXXX")"
trap 'rm -rf "$WORKDIR"' EXIT

echo ">> Cloning Mooncake ${MOONCAKE_REF} from ${MOONCAKE_REPO}..."
git init --quiet "${WORKDIR}/mooncake"
git -C "${WORKDIR}/mooncake" remote add origin "${MOONCAKE_REPO}"
git -C "${WORKDIR}/mooncake" fetch --depth 1 origin "${MOONCAKE_REF}"
git -C "${WORKDIR}/mooncake" checkout FETCH_HEAD
cd "${WORKDIR}/mooncake"
git submodule update --init --recursive

# .git carries clone-specific metadata (index stat data), so shipping it in the
# build context defeats layer caching; prepare submodules here and keep
# dependencies.sh from re-cloning them inside the build.
python3 - <<'PY'
from pathlib import Path

path = Path(".dockerignore")
lines = path.read_text().splitlines()
for pattern in (".git", "**/.git"):
    if pattern not in lines:
        lines.append(pattern)
path.write_text("\n".join(lines) + "\n")
PY

python3 - <<'PY'
from pathlib import Path

path = Path("dependencies.sh")
text = path.read_text()
old = """    echo "Initializing git submodules..."
    git submodule sync --recursive
    check_success "Failed to sync git submodules"
    git submodule update --init --recursive
    check_success "Failed to initialize git submodules"
"""
new = """    if [ -d extern/pybind11 ]; then
        print_success "Git submodules already initialized"
    else
        echo "Initializing git submodules..."
        git submodule sync --recursive
        check_success "Failed to sync git submodules"
        git submodule update --init --recursive
        check_success "Failed to initialize git submodules"
    fi
"""
if old not in text:
    raise SystemExit("upstream dependencies.sh structure changed")
path.write_text(text.replace(old, new, 1))
PY

if ! grep -qE '^ARG[[:space:]]+WITH_KVCS([[:space:]]|=|$)' docker/mooncake.Dockerfile; then
  echo "ERROR: ${MOONCAKE_REF} has no WITH_KVCS support;" \
       "pin a ref containing kvcache-ai/Mooncake#6077" >&2
  exit 2
fi

if [ "${MOONCAKE_DRY_RUN:-0}" = "1" ]; then
  echo ">> Dry run complete"
  exit 0
fi

echo ">> Building with upstream Dockerfile (jobs=${BUILD_JOBS})..."
BUILDKIT_CACHE_DIR="${BUILDKIT_CACHE_DIR:-/data/buildx-cache/mooncake-${cache_arch}}"
mkdir -p "$BUILDKIT_CACHE_DIR"
CACHE_ARGS=(
  --cache-from "type=local,src=${BUILDKIT_CACHE_DIR}"
  --cache-to "type=local,dest=${BUILDKIT_CACHE_DIR},mode=max"
)
BUILD_ARGS=(
  --build-arg "BUILD_JOBS=${BUILD_JOBS}"
  --build-arg "WITH_KVCS=1"
  --build-arg "KVCS_SDK_VERSION=${KVCS_VERSION}"
  --build-arg "KVCS_SDK_URL=${KVCS_SDK_URL}"
  --build-arg "KVCS_SDK_SHA256=${KVCS_SDK_SHA256}"
)

if docker buildx version >/dev/null 2>&1; then
  docker buildx build \
    -f docker/mooncake.Dockerfile \
    "${BUILD_ARGS[@]}" \
    --load \
    ${CACHE_ARGS[@]+"${CACHE_ARGS[@]}"} \
    -t "${IMAGE_NAME}" \
    .
else
  docker build \
    -f docker/mooncake.Dockerfile \
    "${BUILD_ARGS[@]}" \
    -t "${IMAGE_NAME}" \
    .
fi

if [ "${SKIP_IMAGE_VERIFY:-0}" != "1" ]; then
  echo ">> Verifying KVCS SDK ${KVCS_VERSION} in /opt/kvcs-sdk/lib..."
  if ! docker run --rm --entrypoint bash "${IMAGE_NAME}" \
      -c "ls '/opt/kvcs-sdk/lib/libkvcs.so.${KVCS_VERSION}' >/dev/null 2>&1"; then
    echo "ERROR: /opt/kvcs-sdk/lib/libkvcs.so.${KVCS_VERSION} missing from image;" \
         "KVCS build args were likely not consumed" >&2
    docker run --rm --entrypoint bash "${IMAGE_NAME}" -c "ls -l /opt/kvcs-sdk/lib" >&2 || true
    exit 1
  fi
fi

echo ">> Done: ${IMAGE_NAME}"
