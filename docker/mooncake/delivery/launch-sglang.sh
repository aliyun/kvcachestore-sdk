#!/usr/bin/env bash
set -euo pipefail
: "${MODEL:?Set MODEL to the actual model directory or identifier}"
: "${REAL_CLIENT_ADDRESS:?Set the same-Pod RealClient address}"
export MOONCAKE_STANDALONE_STORAGE=1
export MOONCAKE_CLIENT="$REAL_CLIENT_ADDRESS"
exec "${PYTHON:-python3}" -m sglang.launch_server \
  --model-path "$MODEL" \
  --enable-hierarchical-cache \
  --hicache-storage-backend mooncake \
  --hicache-mem-layout page_first \
  --hicache-write-policy write_through \
  --hicache-storage-prefetch-policy timeout "$@"
