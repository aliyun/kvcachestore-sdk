#!/usr/bin/env bash
# Scenario runner for docker/compose/smoke.yaml.
#
# Assertions, in order:
#   1. low-level data plane on efc-1 (kvcs-client-smoke: CLI stat/put/get/
#      delete plus the Python SDK demo over the shared UDS socket and shm)
#   2. ns-create + namespace put via efc-1 (data lands on efc-1's disks,
#      metadata in Redis)
#   3. cross-node get via efc-2 and efc-3: reads of the efc-1 key go through
#      master routing and remote fetch (namespace mode, --redis)
#   4. reverse direction: namespace put via efc-2 and efc-3, get via efc-1
#
# client-2/client-3 are read-write clients, each attached to its own EFC
# (socket + /dev/shm; the SDK uses a fixed /dev/shm path, so one container
# serves exactly one EFC). The compose services define the default assertion
# command; the runner overrides commands for the reverse-direction cases.
#
# Images come from the environment (KVCS_*_IMAGE).
# Usage: bash docker/compose/smoke-run.sh [scenario.yaml]

set -euo pipefail

SCENARIO="${1:-docker/compose/smoke.yaml}"
DC=(docker compose -f "$SCENARIO")
trap '"${DC[@]}" down -v >/dev/null 2>&1 || true' EXIT

echo "=== start full stack (waits for healthy) ==="
# Start the long-running stack only; the short-lived assertion containers
# (client, client-2, client-3) are started on demand via compose run below.
"${DC[@]}" up -d --wait \
  redis kvcs-master kvcs-efc-1 kvcs-efc-2 kvcs-efc-3 \
  kvcs-node-manager-1 kvcs-node-manager-2 kvcs-node-manager-3

echo "=== [1/4] low-level smoke on efc-1 ==="
"${DC[@]}" run --rm client

echo "=== [2/4] namespace put via efc-1 ==="
"${DC[@]}" run --rm client kvcs_cli ns-create \
  --redis redis:6379 --redis-password kvcs123 \
  --name default
"${DC[@]}" run --rm client kvcs_cli put \
  --redis redis:6379 --redis-password kvcs123 \
  --key cross-node-smoke --value written-on-efc-1

echo "=== [3/4] cross-node get via efc-2 and efc-3 ==="
"${DC[@]}" run --rm client-2
"${DC[@]}" run --rm client-3

echo "=== [4/4] reverse: write via efc-2/efc-3, read via efc-1 ==="
"${DC[@]}" run --rm client-2 kvcs_cli put \
  --redis redis:6379 --redis-password kvcs123 \
  --key cross-node-smoke-2 --value written-on-efc-2
"${DC[@]}" run --rm client-3 kvcs_cli put \
  --redis redis:6379 --redis-password kvcs123 \
  --key cross-node-smoke-3 --value written-on-efc-3
"${DC[@]}" run --rm client bash -c '
  set -euo pipefail
  R="--redis redis:6379 --redis-password kvcs123"
  E=$(mktemp)
  if ! G2=$(kvcs_cli get $R --key cross-node-smoke-2 2>"$E"); then
    echo "FAIL: efc-1 read of efc-2 write: $(cat "$E")"; exit 1
  fi
  [ "$G2" = "written-on-efc-2" ] || { echo "FAIL: efc-1 read of efc-2 write: got=$G2 $(cat "$E")"; exit 1; }
  if ! G3=$(kvcs_cli get $R --key cross-node-smoke-3 2>"$E"); then
    echo "FAIL: efc-1 read of efc-3 write: $(cat "$E")"; exit 1
  fi
  [ "$G3" = "written-on-efc-3" ] || { echo "FAIL: efc-1 read of efc-3 write: got=$G3 $(cat "$E")"; exit 1; }
  echo "PASS: efc-1 read the keys written on efc-2 and efc-3"
'

echo "PASS: cross-node read/write verified both directions"
