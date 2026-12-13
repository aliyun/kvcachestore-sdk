#!/usr/bin/env bash
set -euo pipefail
: "${MODEL:?Set MODEL to the actual model directory or identifier.}"
root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
python=${PYTHON:-python3}
config_file=${MOONCAKE_CONFIG_FILE:-$root/kv-transfer-config.json}
config=$("$python" - "$config_file" <<'PY'
import json
import os
import sys
from mooncake_vllm_connector.config import DummyConfig

with open(sys.argv[1], encoding="utf-8") as source:
    config = json.load(source)
if not isinstance(config, dict):
    raise ValueError("KV transfer configuration must be a JSON object")
extra = config.setdefault("kv_connector_extra_config", {})
if not isinstance(extra, dict):
    raise ValueError("kv_connector_extra_config must be a JSON object")
for field, variable in (
    ("real_client_address", "REAL_CLIENT_ADDRESS"),
    ("local_buffer_size", "MOONCAKE_LOCAL_BUFFER_SIZE"),
    ("read_buffer_size", "MOONCAKE_READ_BUFFER_SIZE"),
    ("write_buffer_size", "MOONCAKE_WRITE_BUFFER_SIZE"),
    ("cache_prefix", "MOONCAKE_CACHE_PREFIX"),
):
    if variable in os.environ:
        value = os.environ[variable]
        extra[field] = int(value) if field.endswith("buffer_size") else value
if "MOONCAKE_KV_ROLE" in os.environ:
    config["kv_role"] = os.environ["MOONCAKE_KV_ROLE"]
validated = DummyConfig.from_extra(extra)
if validated.cache_prefix == "auto" and not (
    os.environ.get("VLLM_IMAGE_TAG") or os.environ.get("VLLM_BUILD_COMMIT")
):
    raise ValueError("Set the actual VLLM_IMAGE_TAG or VLLM_BUILD_COMMIT for cache_prefix=auto.")
print(json.dumps(config))
PY
)
exec "$python" -m vllm.entrypoints.cli.main serve "$MODEL" --kv-transfer-config "$config" "$@"
