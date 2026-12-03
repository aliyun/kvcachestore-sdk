#!/usr/bin/env bash
# Scenario runner for docker/compose/smoke.yaml.
#
# Assertions, in order:
#   1. low-level data plane on efc-1 (kvcs-client-smoke: CLI stat/put/get/
#      delete plus the Python SDK demo over the shared UDS socket and shm)
#   2. namespace create + put via efc-1 through the Python SDK (data lands
#      on efc-1's disks, metadata in Redis)
#   3. cross-node get via efc-2 and efc-3 (Python SDK, namespace mode):
#      reads of the efc-1 key go through master routing and remote fetch
#   4. reverse direction: SDK put via efc-2 and efc-3, get via efc-1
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
"${DC[@]}" run --rm client python3 /smoke-assert.py create-ns default
"${DC[@]}" run --rm client python3 /smoke-assert.py put default cross-node-smoke written-on-efc-1

echo "=== [3/4] cross-node get via efc-2 and efc-3 ==="
"${DC[@]}" run --rm client-2
"${DC[@]}" run --rm client-3

echo "=== [4/4] reverse: write via efc-2/efc-3, read via efc-1 ==="
"${DC[@]}" run --rm client-2 python3 /smoke-assert.py put default cross-node-smoke-2 written-on-efc-2
"${DC[@]}" run --rm client-3 python3 /smoke-assert.py put default cross-node-smoke-3 written-on-efc-3
"${DC[@]}" run --rm client python3 /smoke-assert.py get default cross-node-smoke-2 written-on-efc-2
"${DC[@]}" run --rm client python3 /smoke-assert.py get default cross-node-smoke-3 written-on-efc-3

echo "PASS: cross-node read/write verified both directions"
