#!/usr/bin/env bash
set -euo pipefail

export VLLM_SHA MOONCAKE_WHEEL_VERSION
VLLM_SHA=$(jq -er .ref <<<"$INPUTS")
MOONCAKE_WHEEL_VERSION=$(jq -r '."mooncake-wheel-version" // empty' <<<"$INPUTS")
base=$(jq -er '."base-image"' <<<"$INPUTS")
source_tag=${base%@*}
VLLM_BASE_REPOSITORY="${source_tag%:*}" BASE_TAG="${source_tag##*:}" \
  BASE_DIGEST="${base##*@}" OUTPUT_TAG="${IMAGE_NAME##*:}" \
  VLLM_REPOSITORY=vllm-project/vllm RUNNER_TEMP="$WORK_DIR" \
  GITHUB_OUTPUT="$WORK_DIR/overlay" bash docker/vllm/prepare-overlay.sh
grep -Fx "base-image=$base" "$WORK_DIR/overlay"
context=$(sed -n 's/^overlay-dir=//p' "$WORK_DIR/overlay")
test -s "$context/changes.tar"
if [[ -n "$MOONCAKE_WHEEL_VERSION" ]]; then
  mkdir "$context/wheels"
  docker run --rm --platform "linux/$ARCH" --user "$(id -u):$(id -g)" \
    --volume "$context/wheels:/wheels" --entrypoint python3 "$BASE_IMAGE" \
    -B -m pip download --disable-pip-version-check --no-cache-dir --no-deps \
    --only-binary=:all: --dest /wheels "mooncake-transfer-engine-cuda13==$MOONCAKE_WHEEL_VERSION"
fi
docker buildx build --builder default --file "$RECIPE_DIR/Dockerfile" \
  --platform "linux/$ARCH" --network none --load --provenance=false \
  --build-arg BASE_IMAGE --build-arg IMAGE_SOURCE --build-arg VLLM_SHA \
  --build-arg MOONCAKE_WHEEL_VERSION --tag "$IMAGE_NAME" "$context"
docker run --rm -i --network none -e MOONCAKE_WHEEL_VERSION --entrypoint python3 "$IMAGE_NAME" -B - <<'PY'
import os
from importlib.metadata import version
from importlib.util import find_spec

import torch
import vllm

assert torch.version.cuda
print(vllm.__version__, torch.version.cuda)
if expected := os.environ.get("MOONCAKE_WHEEL_VERSION"):
    assert torch.version.cuda.startswith("13.")
    assert version("mooncake-transfer-engine-cuda13") == expected
    assert find_spec("mooncake.store")
PY
