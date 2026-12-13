#!/usr/bin/env bash
set -euo pipefail

version=$(jq -er .version <<<"$INPUTS")
docker buildx build --platform "linux/$ARCH" --load --provenance=false \
  --build-arg "KVCS_VERSION=$version" --tag "$IMAGE_NAME" "docker/$IMAGE"
if [[ "$IMAGE" == kvcs-efc || "$IMAGE" == kvcs-sdk-client ]]; then
  docker run --rm --entrypoint /usr/bin/kvcs_cli "$IMAGE_NAME" -V | grep '^v'
fi
if [[ "$IMAGE" == kvcs-sdk-client ]]; then
  docker run --rm --entrypoint python3 "$IMAGE_NAME" -B -c 'import kvcs'
fi
bash scripts/scan-secrets.sh image "$IMAGE_NAME"
