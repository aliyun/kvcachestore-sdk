#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

usage() {
  echo "Usage: $0 BOM COMPONENT {amd64|arm64} [--dry-run|--push]" >&2
  exit 2
}
[[ $# == 3 || $# == 4 ]] || usage
bom=$1
component=$2
export ARCH=$3
mode=${4:---local}
case "$mode" in --local|--dry-run|--push) ;; *) usage ;; esac
case "$ARCH" in amd64|arm64) ;; *) usage ;; esac
plan=$(python3 -B scripts/bom.py plan "$bom" "$component")
tag="bom-$bom-local-$ARCH"
namespace=kvcs-local
if [[ "$mode" == --push ]]; then
  [[ "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ && "${GITHUB_RUN_ATTEMPT:-}" =~ ^[0-9]+$ ]] || usage
  tag="bom-$bom-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT-$ARCH"
  namespace=ghcr.io/aliyun/kvcs
  mkdir -p image-digests
fi

build_one() (
  export RECIPE_DIR="$PWD/bom/$bom/$group" IMAGE_NAME="$namespace/$IMAGE:$tag"
  export IMAGE_SOURCE="https://github.com/${GITHUB_REPOSITORY:-aliyun/kvcachestore-sdk}"
  echo "$RECIPE_DIR/build.sh -> $IMAGE_NAME (linux/$ARCH) $INPUTS"
  if [[ "$mode" == --dry-run ]]; then exit 0; fi

  export WORK_DIR
  WORK_DIR=$(mktemp -d)
  trap 'rm -rf "$WORK_DIR"' EXIT
  local base
  base=$(jq -r '."base-image" // empty' <<<"$INPUTS")
  if [[ -n "$base" ]]; then
    export BASE_IMAGE="kvcs-local/$IMAGE-base:$tag-$$"
    docker pull --platform "linux/$ARCH" "$base"
    docker tag "$base" "$BASE_IMAGE"
    trap 'docker image rm "$BASE_IMAGE" >/dev/null || true; rm -rf "$WORK_DIR"' EXIT
  fi
  bash "$RECIPE_DIR/build.sh"
  test "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$IMAGE_NAME")" = "linux/$ARCH"
  if [[ "$mode" != --push ]]; then exit 0; fi

  docker push "$IMAGE_NAME" | tee "$WORK_DIR/push.log"
  digest=$(sed -nE 's/^.*: digest: (sha256:[a-f0-9]{64}) size: [0-9]+$/\1/p' "$WORK_DIR/push.log")
  [[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]
  printf '%s\n' "$digest" > "image-digests/$IMAGE-$ARCH.digest"
)

export INPUTS IMAGE
rows=$(jq -ce '.[]' <<<"$plan")
while IFS= read -r row; do
  group=$(jq -r .component <<<"$row")
  IMAGE=$(jq -r .image <<<"$row")
  INPUTS=$(jq -c .inputs <<<"$row")
  build_one
done <<<"$rows"
