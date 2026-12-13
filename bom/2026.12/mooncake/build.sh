#!/usr/bin/env bash
set -euo pipefail

export MOONCAKE_REF KVCS_VERSION
MOONCAKE_REF=$(jq -er .ref <<<"$INPUTS")
KVCS_VERSION=$(jq -er '."kvcs-sdk-version"' <<<"$INPUTS")
MOONCAKE_REPO=https://github.com/kvcache-ai/Mooncake.git \
  MOONCAKE_DRY_RUN=0 BUILD_JOBS="${BUILD_JOBS:-16}" bash docker/mooncake/build.sh
bash scripts/scan-secrets.sh image-builtin "$IMAGE_NAME"
