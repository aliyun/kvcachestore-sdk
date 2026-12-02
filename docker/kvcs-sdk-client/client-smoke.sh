#!/usr/bin/env bash

# client-smoke.sh — mock client container self-check: one CLI and one Python SDK pass over the EFC data plane.
#
# Installed in the image as /usr/local/bin/kvcs-client-smoke:
#   kubectl exec -it <pod> -c client -- kvcs-client-smoke
#   docker exec <container> kvcs-client-smoke
#
# Low-level mode only (single-node direct connection to the local EFC, no Redis or
# node-manager): this exercises exactly the "client → sidecar EFC" UDS + shared-memory
# segment. The namespace-level path needs Redis; verify with kvcs_cli --redis <host:port>.

set -euo pipefail

SOCKET="${KVCS_GRPC_SOCKET:-/var/run/kvcs/efc-grpc.sock}"
KEY="kvcs-client-smoke-$(hostname)-$$"
VALUE="kvcs-client-smoke-payload"

# This script stays low-level throughout; kvcs_cli treats KVCS_REDIS like an explicit
# --redis and rejects it together with --low-level. Helm injects the variable by default
# (client.injectRedis=true), so unset it here — otherwise put/get/delete fail with "mutually exclusive" instead of exercising the path.
unset KVCS_REDIS KVCS_REDIS_PASSWORD

fail() {
    echo "FAIL: $*" >&2
    exit 1
}

if [ ! -S "$SOCKET" ]; then
    fail "EFC socket missing: $SOCKET (check that EFC is ready and this container mounts $(dirname "$SOCKET") and /dev/shm)"
fi

echo "=== [1/4] kvcs_cli stat ==="
kvcs_cli stat --grpc-socket "$SOCKET" || fail "kvcs_cli stat"

echo "=== [2/4] kvcs_cli put ==="
kvcs_cli put --low-level --grpc-socket "$SOCKET" --key "$KEY" --value "$VALUE" ||
    fail "kvcs_cli put"

echo "=== [3/4] kvcs_cli get ==="
# Non-tty output is the exact value (no "value: " prefix, no trailing newline); compare directly.
GOT="$(kvcs_cli get --low-level --grpc-socket "$SOCKET" --key "$KEY")" ||
    fail "kvcs_cli get"
[ "$GOT" = "$VALUE" ] || fail "kvcs_cli get mismatch: got='$GOT' want='$VALUE'"
kvcs_cli delete --low-level --grpc-socket "$SOCKET" "$KEY" || fail "kvcs_cli delete"

echo "=== [4/4] Python SDK (KvcsLowLevelClient) ==="
KVCS_E2E_GRPC_SOCKET="$SOCKET" \
    python3 /opt/kvcs-sdk/python/lowlevel_demo/demo.py ||
    fail "python lowlevel demo"

echo "PASS: CLI and Python SDK both reached EFC ($SOCKET)"
