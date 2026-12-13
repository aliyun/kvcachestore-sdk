#!/bin/bash
# Build Mooncake with the KVCS SDK using upstream's own Dockerfile.
#
# Upstream (kvcache-ai/Mooncake#6077) installs the SDK from the official
# signed KVCS apt repository behind the WITH_KVCS / KVCS_VERSION build args.
# This script clones upstream main by default, passes those args, and
# verifies the SDK version in the image.

set -euo pipefail

SDK_ROOT="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
SDK_SHA="$(git -C "$SDK_ROOT" rev-parse HEAD)"
MOONCAKE_CPU_RELEASE="${MOONCAKE_CPU_RELEASE:-0}"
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

# Original workflow inputs are sufficient: an independent release tag selects
# CPU packaging; floating/scheduled tags keep upstream's CUDA recipe.
IMAGE_TAG="${IMAGE_NAME##*:}"
if [[ "$MOONCAKE_CPU_RELEASE" = "1" || "$IMAGE_TAG" == *-pr* || "$IMAGE_TAG" == *-kvcs[0-9]* ]]; then
  [[ "$MOONCAKE_REF" =~ ^[0-9a-f]{40}$ ]] || {
    echo "ERROR: CPU release requires a public full 40-character Mooncake SHA" >&2
    exit 2
  }
  [ "$KVCS_VERSION" = "0.6.0" ] || {
    echo "ERROR: this release supports libkvcs 0.6.0 only" >&2
    exit 2
  }
  [[ "$IMAGE_NAME" =~ ^ghcr\.io/aliyun/kvcs/mooncake:([0-9][a-zA-Z0-9_.-]*)-pr([1-9][0-9]*)-([0-9a-f]{12})-kvcs0\.6\.0-(amd64|arm64)$ ]] || {
    echo "ERROR: CPU release requires version-pr<positivePR>-<sha12>-kvcs0.6.0-<arch>; no floating tags" >&2
    exit 2
  }
  TAG_VERSION="${BASH_REMATCH[1]}"
  MOONCAKE_PR="${BASH_REMATCH[2]}"
  TAG_SHA="${BASH_REMATCH[3]}"
  TARGETARCH="${BASH_REMATCH[4]}"
  [ "$TAG_SHA" = "${MOONCAKE_REF:0:12}" ] && [ "${#IMAGE_TAG}" -le 128 ] || {
    echo "ERROR: release tag SHA or length mismatch" >&2
    exit 2
  }
  case "$(uname -m)" in
    x86_64) HOSTARCH=amd64 ;;
    aarch64|arm64) HOSTARCH=arm64 ;;
    *) echo "ERROR: unsupported native architecture" >&2; exit 2 ;;
  esac
  [ "$TARGETARCH" = "$HOSTARCH" ] || {
    echo "ERROR: release tag architecture does not match native host" >&2
    exit 2
  }
  MOONCAKE_CPU_RELEASE=1
fi

WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/mooncake-build.XXXXXX")"
trap 'rm -rf "$WORKDIR"' EXIT

echo ">> Cloning Mooncake ${MOONCAKE_REF} from ${MOONCAKE_REPO}..."
git init --quiet "${WORKDIR}/mooncake"
git -C "${WORKDIR}/mooncake" remote add origin "${MOONCAKE_REPO}"
git -C "${WORKDIR}/mooncake" fetch --depth 1 origin "${MOONCAKE_REF}"
git -C "${WORKDIR}/mooncake" checkout FETCH_HEAD
cd "${WORKDIR}/mooncake"

SOURCE_SHA="$(git rev-parse HEAD)"
if [ "$MOONCAKE_CPU_RELEASE" = "1" ]; then
  [ "$SOURCE_SHA" = "$MOONCAKE_REF" ] || {
    echo "ERROR: checked-out Mooncake SHA differs from requested full SHA" >&2
    exit 2
  }
  SOURCE_VERSION="$(python3 -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')"
  [ "$TAG_VERSION" = "${SOURCE_VERSION//+/-}" ] || {
    echo "ERROR: release tag version differs from source pyproject version $SOURCE_VERSION" >&2
    exit 2
  }
  git fetch --depth 1 https://github.com/kvcache-ai/Mooncake.git "refs/pull/$MOONCAKE_PR/head"
  [ "$(git rev-parse FETCH_HEAD)" = "$SOURCE_SHA" ] || {
    echo "ERROR: release source SHA is not the actual upstream PR head" >&2
    exit 2
  }
  # Archive the pinned SDK commit, never the uncommitted working tree. Missing
  # backend/helper paths fail closed until the reviewed SDK branch includes them.
  mkdir -p .kvcs-delivery/connector .kvcs-delivery/sglang-backend .kvcs-sdk
  git -C "$SDK_ROOT" archive "$SDK_SHA" \
    integrations/mooncake-vllm-connector integrations/mooncake-sglang-backend \
    docker/mooncake/delivery docker/mooncake/release_manifest.py \
    docker/mooncake/release.Dockerfile | tar -x -C .kvcs-sdk
  cp .kvcs-sdk/docker/mooncake/release.Dockerfile .kvcs-release.Dockerfile
  cp -a .kvcs-sdk/integrations/mooncake-vllm-connector/. .kvcs-delivery/connector/
  cp -a .kvcs-sdk/integrations/mooncake-sglang-backend/. .kvcs-delivery/sglang-backend/
  cp -a .kvcs-sdk/docker/mooncake/delivery/. .kvcs-delivery/
  cp .kvcs-sdk/docker/mooncake/release_manifest.py .kvcs-delivery/
  rm -rf .kvcs-sdk
  if [ "${MOONCAKE_DRY_RUN:-0}" = "1" ]; then
    echo ">> CPU release inputs resolved (Mooncake=$SOURCE_SHA SDK=$SDK_SHA libkvcs=$KVCS_VERSION arch=$TARGETARCH)"
    exit 0
  fi
  # The workflow publishes both the arch tag and base index. Neither may exist.
  # Only an explicit registry not-found response establishes absence; auth,
  # transport and other failures must not be interpreted as permission to push.
  for candidate in "$IMAGE_NAME" "${IMAGE_NAME%-${TARGETARCH}}"; do
    if docker buildx imagetools inspect "$candidate" > "$WORKDIR/inspect.log" 2>&1; then
      echo "ERROR: release image tag already exists: $candidate" >&2
      exit 2
    elif ! python3 - "$WORKDIR/inspect.log" "$candidate" <<'PY'
import pathlib, re, sys
text = pathlib.Path(sys.argv[1]).read_text().lower()
absent = (re.search(r'manifest unknown|no such manifest', text)
          or re.search(r'(?:^|\n)error: ' + re.escape(sys.argv[2].lower()) + r': not found\s*$', text))
blocked = re.search(r'unauthorized|denied|forbidden|authentication|timeout|connection|tls|no such host', text)
sys.exit(0 if absent and not blocked else 1)
PY
    then
      echo "ERROR: could not confirm release image tag absence: $candidate" >&2
      exit 2
    fi
  done
  [ "$(git rev-parse HEAD)" = "$MOONCAKE_REF" ] || exit 2
  docker buildx build --platform "linux/$TARGETARCH" --load --provenance=false \
    --build-arg "MOONCAKE_SHA=$SOURCE_SHA" --build-arg "SDK_SHA=$SDK_SHA" \
    --build-arg "MOONCAKE_PR=$MOONCAKE_PR" --build-arg "IMAGE_NAME=$IMAGE_NAME" \
    --build-arg "KVCS_VERSION=$KVCS_VERSION" --build-arg "KVCS_APT_VERSION=0.6.0-1" \
    --build-arg "BUILD_JOBS=$BUILD_JOBS" \
    -f .kvcs-release.Dockerfile -t "$IMAGE_NAME" .
  docker run --rm --entrypoint python "$IMAGE_NAME" -c '
from mooncake.store import MooncakeDistributedStore
s = MooncakeDistributedStore()
assert type(s.safe_close_supported) is bool
assert callable(s.register_key_prefixes)
'
  docker run --rm --entrypoint mooncake_master "$IMAGE_NAME" --version
  docker run --rm --entrypoint mooncake_client "$IMAGE_NAME" --version
  exit 0
fi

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
