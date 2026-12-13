#!/usr/bin/env bash
set -euo pipefail

docker buildx build --builder default --platform "linux/$ARCH" \
  --build-arg BASE_IMAGE --build-arg IMAGE_SOURCE --network none \
  --load --provenance=false --tag "$IMAGE_NAME" "$RECIPE_DIR"
docker run --rm --network none --entrypoint python3 "$IMAGE_NAME" -B \
  -c 'import sglang; print(sglang.__version__)'
