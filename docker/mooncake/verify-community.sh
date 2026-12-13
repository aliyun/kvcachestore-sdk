#!/usr/bin/env bash
set -euo pipefail
: "${FRAMEWORK:?Set the framework}"
: "${COMMUNITY_IMAGE:?Set the fixed stock image}"
: "${SERVICE_IMAGE:?Set the published Mooncake service image and immutable digest}"
[[ "$SERVICE_IMAGE" =~ ^ghcr.io/aliyun/kvcs/mooncake:[a-zA-Z0-9_.-]+@sha256:[0-9a-f]{64}$ ]] || exit 2
: "${MOONCAKE_DUMMY_TEST_ADDRESS:?Use an authorized isolated RealClient}"
: "${METRICS_URL:?Supply actual KVCS metrics}"
: "${GET_COUNTER:?Supply the actual KVCS GET counter name}"
: "${BYTES_COUNTER:?Supply the actual KVCS byte counter name}"
: "${MOONCAKE_TEST_MODEL_PATH:?Set an existing local acceptance model directory}"
[[ -d "$MOONCAKE_TEST_MODEL_PATH" ]] || { printf '%s\n' 'Acceptance model directory does not exist' >&2; exit 2; }
model_path=$(realpath -- "$MOONCAKE_TEST_MODEL_PATH")
case "$FRAMEWORK" in vllm|sglang) ;; *) exit 2 ;; esac
export VLLM_IMAGE_TAG="${COMMUNITY_IMAGE##*:}"
root=$(git rev-parse --show-toplevel)
work=$(mktemp -d)
container=''
trap 'if [ -n "$container" ]; then docker rm "$container" >/dev/null; fi; rm -rf "$work"' EXIT
DOCKER_CONFIG="$work/anonymous-docker" docker pull "$SERVICE_IMAGE"
container=$(docker create "$SERVICE_IMAGE")
docker cp "$container:/opt/release/." "$work/"
docker rm "$container" >/dev/null
container=''
(cd "$work" && sha256sum --check SHA256SUMS)
if ! docker image inspect "$COMMUNITY_IMAGE" >/dev/null 2>&1; then
  docker pull --platform linux/amd64 "$COMMUNITY_IMAGE"
fi
docker image inspect "$COMMUNITY_IMAGE" --format '{{json .RepoDigests}}'
docker run --rm --platform linux/amd64 --gpus all --network host --ipc host \
  --mount "type=bind,src=$root,dst=/integration,readonly" \
  --mount "type=bind,src=$work,dst=/release,readonly" \
  --mount "type=bind,src=$model_path,dst=/acceptance-model,readonly" \
  -e FRAMEWORK -e VLLM_IMAGE_TAG -e MOONCAKE_DUMMY_TEST_ADDRESS -e METRICS_URL -e GET_COUNTER -e BYTES_COUNTER \
  --entrypoint bash "$COMMUNITY_IMAGE" -c '
set -euo pipefail
python3 -m pip uninstall -y mooncake-transfer-engine-cuda13
bash /release/install.sh "$FRAMEWORK"
python3 /integration/docker/mooncake/verify_community.py "$FRAMEWORK" \
  --delivery-dir /release --real-client-address "$MOONCAKE_DUMMY_TEST_ADDRESS" --metrics-url "$METRICS_URL" \
  --get-counter "$GET_COUNTER" --bytes-counter "$BYTES_COUNTER" --gpu --model-path /acceptance-model
python3 -m pip install pytest
if [ "$FRAMEWORK" = vllm ]; then
  python3 -m pytest -p no:cacheprovider /integration/integrations/mooncake-vllm-connector/tests/test_integration.py -q
else
  python3 -m pytest -p no:cacheprovider /integration/integrations/mooncake-sglang-backend/tests -q
fi
'
