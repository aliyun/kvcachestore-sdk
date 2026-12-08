#!/bin/bash
# Build Mooncake with the KVCS SDK using upstream's own Dockerfile.
#
# Upstream (kvcache-ai/Mooncake#6077) installs the SDK from the official
# signed KVCS apt repository behind the WITH_KVCS / KVCS_VERSION build args.
# This script clones upstream main by default, passes those args, and
# verifies the SDK version in the image.

set -euo pipefail

MOONCAKE_REPO="${MOONCAKE_REPO:-https://github.com/kvcache-ai/Mooncake.git}"
MOONCAKE_REF="${MOONCAKE_REF:-main}"
KVCS_VERSION="${KVCS_VERSION:-}"
IMAGE_NAME="${IMAGE_NAME:-mooncake-kvcs}"
BUILD_JOBS="${BUILD_JOBS:-$(python3 -c 'import os; print(os.cpu_count() or 2)')}"
KVCS_REPO_URL="${KVCS_REPO_URL:-https://kvcachestore.oss-cn-hangzhou.aliyuncs.com}"

case "$MOONCAKE_REF" in
  ''|*[!0-9a-zA-Z._/+~-]*)
    echo "ERROR: invalid MOONCAKE_REF: ${MOONCAKE_REF}" >&2
    exit 2
    ;;
esac
# git fetch cannot resolve abbreviated commit SHAs remotely; a 7-39 char
# hex string is almost certainly one, so fail fast with the fix instead of
# the cryptic "couldn't find remote ref".
if [[ "$MOONCAKE_REF" =~ ^[0-9a-f]{7,39}$ ]]; then
  echo "ERROR: MOONCAKE_REF '${MOONCAKE_REF}' looks like an abbreviated commit SHA;" \
       "use the full 40-char SHA (git fetch cannot resolve abbreviated SHAs)" >&2
  exit 2
fi

case "$MOONCAKE_REPO" in
  https://*|http://*|git@*|/*) ;;
  *)
    echo "ERROR: invalid MOONCAKE_REPO: ${MOONCAKE_REPO}" >&2
    exit 2
    ;;
esac

if [ -z "$KVCS_VERSION" ]; then
  echo ">> Resolving latest libkvcs from ${KVCS_REPO_URL}..."
  KVCS_VERSION="$(bash "$(dirname "$0")/resolve_libkvcs_version.sh")"
fi
case "$KVCS_VERSION" in
  ''|*[!0-9a-zA-Z._~-]*)
    echo "ERROR: invalid KVCS_VERSION: ${KVCS_VERSION}" >&2
    exit 2
    ;;
esac

WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/mooncake-build.XXXXXX")"
trap 'rm -rf "$WORKDIR"' EXIT

echo ">> Cloning Mooncake ${MOONCAKE_REF} from ${MOONCAKE_REPO}..."
git init --quiet "${WORKDIR}/mooncake"
git -C "${WORKDIR}/mooncake" remote add origin "${MOONCAKE_REPO}"
git -C "${WORKDIR}/mooncake" fetch --depth 1 origin "${MOONCAKE_REF}"
git -C "${WORKDIR}/mooncake" checkout FETCH_HEAD
cd "${WORKDIR}/mooncake"

for arg in WITH_KVCS KVCS_VERSION; do
  if ! grep -qE "^ARG[[:space:]]+${arg}([[:space:]]|=|$)" docker/mooncake.Dockerfile; then
    echo "ERROR: ${MOONCAKE_REF} has no ${arg} build arg;" \
         "pin a ref containing kvcache-ai/Mooncake#6077" >&2
    exit 2
  fi
done

if [ "${MOONCAKE_DRY_RUN:-0}" = "1" ]; then
  echo ">> Dry run complete (KVCS_VERSION=${KVCS_VERSION})"
  exit 0
fi

echo ">> Building with upstream Dockerfile (libkvcs ${KVCS_VERSION}, jobs=${BUILD_JOBS})..."
BUILD_ARGS=(
  --build-arg "BUILD_JOBS=${BUILD_JOBS}"
  --build-arg "WITH_KVCS=1"
  --build-arg "KVCS_VERSION=${KVCS_VERSION}"
)

if docker buildx version >/dev/null 2>&1; then
  docker buildx build \
    -f docker/mooncake.Dockerfile \
    "${BUILD_ARGS[@]}" \
    --load \
    --provenance=false \
    -t "${IMAGE_NAME}" \
    .
else
  docker build \
    -f docker/mooncake.Dockerfile \
    "${BUILD_ARGS[@]}" \
    -t "${IMAGE_NAME}" \
    .
fi

echo ">> Verifying libkvcs ${KVCS_VERSION} in image..."
installed="$(docker run --rm --entrypoint dpkg-query "${IMAGE_NAME}" -W -f '${Version}' libkvcs)" || {
  echo "ERROR: libkvcs is not installed in ${IMAGE_NAME}" >&2
  exit 1
}
case "$installed" in
  "${KVCS_VERSION}"|"${KVCS_VERSION}-"*) ;;
  *)
    echo "ERROR: image has libkvcs ${installed}, expected ${KVCS_VERSION}" >&2
    exit 1
    ;;
esac
docker run --rm --entrypoint bash "${IMAGE_NAME}" -c '
  set -euo pipefail
  python -c "import mooncake"
  so="$(ls /usr/local/lib/python3*/dist-packages/mooncake/_store*.so | head -n1)"
  ldd "$so" | grep -F libkvcs >/dev/null
'

echo ">> Done: ${IMAGE_NAME}"
