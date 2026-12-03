#!/usr/bin/env python3
"""Namespace-mode SDK assertions for the cross-node smoke scenario.

Runs inside a kvcs-sdk-client container (SDK sources are on PYTHONPATH and
the per-node EFC socket is mounted at /var/run/kvcs/efc-grpc.sock):

    python3 /smoke-assert.py create-ns <namespace>
    python3 /smoke-assert.py put <namespace> <key> <value>
    python3 /smoke-assert.py get <namespace> <key> <value>

Redis comes from KVCS_REDIS / KVCS_REDIS_PASSWORD: every client asserts
through its own EFC while namespace metadata resolves via Redis. Results
are asserted structurally (status / data) instead of parsing CLI output.
"""

import os
import sys

from kvcs import GetItemOpt, KvcsClient, PutItem

SOCKET = "/var/run/kvcs/efc-grpc.sock"
DEADLINE_S = 10.0


def main() -> int:
    args = sys.argv[1:]
    if (args and args[0], len(args)) not in (("create-ns", 2), ("put", 4), ("get", 4)):
        print(f"usage: {sys.argv[0]} create-ns <ns> | put|get <ns> <key> <value>",
              file=sys.stderr)
        return 2
    op, ns = args[0], args[1]
    client = KvcsClient(
        efc_socket=SOCKET,
        redis_endpoints=["tcp://" + os.environ["KVCS_REDIS"]],
        redis_password=os.environ.get("KVCS_REDIS_PASSWORD", ""),
    )
    try:
        if op == "create-ns":
            client.create_namespace(ns)
            print(f"PASS: created namespace {ns}")
        elif op == "put":
            key, value = args[2], args[3].encode()
            r = client.batch_put(ns, [PutItem(key=key, value=[value])],
                                 deadline_s=DEADLINE_S)
            assert r[0].status == 0, f"put {ns}/{key}: status={r[0].status}"
            print(f"PASS: put {ns}/{key} at {r[0].location}")
        else:
            key, value = args[2], args[3].encode()
            g = client.batch_get_items(ns, [GetItemOpt(key=key)],
                                       deadline_s=DEADLINE_S)
            assert g[0].data == value, (
                f"get {ns}/{key}: status={g[0].status} "
                f"data={g[0].data!r} want={value!r}")
            print(f"PASS: get {ns}/{key} == {value.decode()}")
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
