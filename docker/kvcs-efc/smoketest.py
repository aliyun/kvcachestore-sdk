#!/usr/bin/env python3
"""kvcs_cli smoketest — run all subcommands and produce JUnit XML.

Usage:
    smoketest.py [--redis ENDPOINT] [--redis-password PWD]
                 [--remote-location HOST:PORT] [--output FILE]
                 [--quiet] [--trace] [--kvcs-cli PATH]

Without --redis: low-level mode (single EFC), skips commands that need redis.
With    --redis: full mode (E2E stack), runs all 14 subcommands.
With    --remote-location: adds remote put/get bench via --location.
With    --trace: enables business-level latency tracing for put/get/delete/query.

JUnit XML written to --output file if given; omitted means no XML output.
Command input/output printed to stderr by default; --quiet suppresses it.
"""

import argparse
import json
import os
import random
import subprocess
import sys
import time
from xml.etree.ElementTree import Element, SubElement, ElementTree

NAMESPACE = f"smoketest-{os.getpid()}"
KEY = "smk-test-key"
# Production-shaped key with ':' ("name:v2:<sha>_2"); legal per the relaxed
# key charset (only namespaces still reject ':').
COLON_KEY = "smk.test-key:v2:d41d8cd98f00b204e9800998ecf8427e_2"
VALUE = "smoketest-value-12345678"
BENCH_DURATION = "1"
BENCH_BATCHES = "1"
BENCH_BATCH_SIZE = "1"
BENCH_WARMUP_KEYS = "1"


GREEN = "\033[32m"
RED = "\033[31m"
YELLOW = "\033[33m"
RESET = "\033[0m"


def log(msg):
    print(f"  {msg}", file=sys.stderr, flush=True)


def banner(msg):
    print(f"\n=== {msg} ===", file=sys.stderr, flush=True)


class TestResult:
    __slots__ = ("name", "elapsed", "status", "message", "output")

    def __init__(self, name):
        self.name = name
        self.elapsed = 0.0
        self.status = "pass"
        self.message = ""
        self.output = ""


class SmokeTest:
    def __init__(self, cli, redis, redis_pw, remote_location, verbose=True, trace=False):
        self.cli = cli
        self.redis = redis
        self.redis_pw = redis_pw
        self.remote_location = remote_location
        self.verbose = verbose
        self.trace = trace
        self.results = []
        self._node_id = None

    def has_redis(self):
        return self.redis is not None

    def _base_args(self):
        return [self.cli]

    def _redis_args(self):
        args = ["--redis", self.redis]
        if self.redis_pw:
            args += ["--redis-password", self.redis_pw]
        return args

    def run_cmd(self, args, check_output=None):
        if self.verbose:
            log(f"$ {' '.join(args)}")
        proc = subprocess.run(args, capture_output=True, text=True, timeout=120)
        combined = proc.stdout + proc.stderr
        if self.verbose and combined.strip():
            for line in combined.strip().splitlines():
                log(f"  {line}")
        if proc.returncode != 0:
            raise RuntimeError(
                f"exit code {proc.returncode}\n{combined}"
            )
        if check_output and check_output not in combined:
            raise RuntimeError(
                f"expected '{check_output}' in output\n{combined}"
            )
        return combined

    def run_cmd_expect_error(self, args, expect_stderr):
        if self.verbose:
            log(f"$ {' '.join(args)}")
        proc = subprocess.run(args, capture_output=True, text=True, timeout=120)
        if self.verbose and proc.stderr.strip():
            for line in proc.stderr.strip().splitlines():
                log(f"  {line}")
        if proc.returncode == 0:
            raise RuntimeError(f"expected non-zero exit, got 0\n{proc.stdout + proc.stderr}")
        if expect_stderr not in proc.stderr:
            raise RuntimeError(f"expected '{expect_stderr}' in stderr\n{proc.stderr}")
        return proc.stderr

    def run_case(self, name, fn):
        r = TestResult(name)
        banner(name)
        t0 = time.monotonic()
        try:
            output = fn()
            r.output = output or ""
            log(f"{GREEN}PASS{RESET}")
        except Exception as e:
            r.status = "fail"
            r.message = str(e)
            r.output = str(e)
            log(f"{RED}FAIL: {e}{RESET}")
        r.elapsed = time.monotonic() - t0
        self.results.append(r)

    def skip_case(self, name, reason):
        banner(name)
        r = TestResult(name)
        r.status = "skip"
        r.message = reason
        log(f"{YELLOW}SKIP: {reason}{RESET}")
        self.results.append(r)

    # ── Test cases ──────────────────────────────────────────────

    def test_stat(self):
        return self.run_cmd(self._base_args() + ["stat"])

    def test_mp_stat(self):
        out = self.run_cmd(self._base_args() + ["mp-stat"])
        if "no kvcachestore mountpoints" in out:
            return out
        for col in ("MOUNTPOINT_ID", "TOTAL", "USED", "USAGE"):
            if col not in out:
                raise RuntimeError(f"mp-stat: missing column '{col}'\n" + out)
        data_lines = [l for l in out.splitlines()
                      if l.strip() and not l.startswith("MOUNTPOINT_ID") and not l.startswith("---")]
        if not data_lines:
            raise RuntimeError("mp-stat: no data rows\n" + out)
        return out

    def test_list(self):
        return self.run_cmd(self._base_args() + ["list", "--low-level"])

    def test_errno_list(self):
        # Offline table: bare `errno` and `--list` print the same rows,
        # sorted by value (not the old domain-grouped 1..133 then 1..8 layout).
        out = self.run_cmd(self._base_args() + ["errno"])
        for needle in ("ENOSPC", "No space left on device", "namespace_not_found", "EHWPOISON"):
            if needle not in out:
                raise RuntimeError(f"expected '{needle}' in errno table\n{out}")
        # Value-order sanity: each 1..8 status twin must sit directly below its
        # errno counterpart (value-sorted list).  A bare "exists" check would
        # pass the old unsorted layout where all 8 status rows trail the 133
        # errno rows, so assert the positional gap instead.
        lines = out.splitlines()
        idx_by_name = {}
        for i, ln in enumerate(lines):
            parts = ln.split()
            if parts:
                idx_by_name[parts[0]] = i
        for errno_name, status_name, val in [
            ("EPERM", "not_found", 1),
            ("EINTR", "resource_exhausted", 4),
            ("ENXIO", "namespace_not_found", 6),
        ]:
            if errno_name not in idx_by_name:
                raise RuntimeError(f"missing errno row '{errno_name}' in list\n{out}")
            if status_name not in idx_by_name:
                raise RuntimeError(f"missing status row '{status_name}' in list\n{out}")
            gap = idx_by_name[status_name] - idx_by_name[errno_name]
            if gap != 1:
                raise RuntimeError(
                    f"value {val}: expected '{status_name}' directly below '{errno_name}' "
                    f"(gap={gap})\n{out}"
                )
        return self.run_cmd(self._base_args() + ["errno", "--list"], check_output="EHWPOISON")

    def test_errno_by_number(self):
        # put/get/delete print rc=-<errno>; the negative form must resolve too.
        out = ""
        for arg in ("28", "-28"):
            out = self.run_cmd(self._base_args() + ["errno", arg])
            if "ENOSPC" not in out or "No space left on device" not in out:
                raise RuntimeError(f"errno {arg}: expected the ENOSPC row\n{out}")
        return out

    def test_errno_by_name(self):
        self.run_cmd(
            self._base_args() + ["errno", "ENOSPC"], check_output="No space left on device"
        )
        # status_str() spelling (the form control-plane errors print) must resolve
        # too. Pin name/value as fields: a bare "1" would also match any other
        # row, so it could never fail.
        out = self.run_cmd(
            self._base_args() + ["errno", "not_found"], check_output="Key or entry not found"
        )
        if out.split()[:3] != ["not_found", "1", "Key"]:
            raise RuntimeError(f"errno not_found: unexpected row\n{out}")
        return out

    def test_errno_status(self):
        # Codes 1..8 exist in both domains: rc=-3 is the data-plane form (errno
        # domain first), status=3 the control-plane form (status domain first).
        # Assert the order, not merely the presence of both rows.
        out = self.run_cmd(self._base_args() + ["errno", "-3"], check_output="unavailable")
        if out.index("ESRCH") > out.index("unavailable"):
            raise RuntimeError(f"errno -3: expected the errno row first\n{out}")
        out = self.run_cmd(self._base_args() + ["errno", "5"], check_output="invalid_argument")
        if out.index("invalid_argument") > out.index("EIO"):
            raise RuntimeError(f"errno 5: expected the status row first\n{out}")
        return out

    def test_errno_search(self):
        return self.run_cmd(
            self._base_args() + ["errno", "--search", "space left"], check_output="ENOSPC"
        )

    def test_errno_miss(self):
        self.run_cmd_expect_error(
            self._base_args() + ["errno", "99999"], expect_stderr="no match"
        )
        return self.run_cmd_expect_error(
            self._base_args() + ["errno", "ENOSUCH"], expect_stderr="no match"
        )

    def test_errno_unknown_option(self):
        return self.run_cmd_expect_error(
            self._base_args() + ["errno", "--bogus"], expect_stderr="unknown option"
        )

    def test_errno_separator_needs_key(self):
        # `--` must not silently degrade into a full listing.
        return self.run_cmd_expect_error(
            self._base_args() + ["errno", "--"], expect_stderr="requires a CODE or NAME"
        )

    def test_list_pooled(self):
        return self.run_cmd(self._base_args() + ["list"] + self._redis_args())

    def test_list_pooled_after_put(self):
        # pooled list must see the key put just wrote (same ns semantics).
        output = self.run_cmd(
            self._base_args() + ["list", "--ns", NAMESPACE] + self._redis_args()
        )
        if KEY not in output:
            raise RuntimeError(f"key '{KEY}' not found in pooled list output\n{output}")
        return output

    def test_ns_create(self):
        return self.run_cmd(
            self._base_args() + ["ns-create", "--name", NAMESPACE] + self._redis_args()
        )

    def test_ns_create_duplicate(self):
        # Re-creating an existing namespace is rejected, not silently overwritten.
        return self.run_cmd_expect_error(
            self._base_args() + ["ns-create", "--name", NAMESPACE] + self._redis_args(),
            expect_stderr="already exists",
        )

    def test_ns_get(self):
        return self.run_cmd(
            self._base_args() + ["ns-get", "--name", NAMESPACE] + self._redis_args()
        )

    def test_ns_get_not_found(self):
        return self.run_cmd_expect_error(
            self._base_args() + ["ns-get", "--name", "no-such-ns-smoketest"] + self._redis_args(),
            expect_stderr="not found",
        )

    def test_ns_get_redis_unavailable(self):
        # Closed port simulates unreachable Redis; ping throws → rethrow std::runtime_error("redis unavailable")
        # → main has no catch → terminate; stderr contains "redis unavailable".
        args = self._base_args() + ["ns-get", "--name", "any-ns", "--redis", "tcp://127.0.0.1:1"]
        if self.redis_pw:
            args += ["--redis-password", self.redis_pw]
        return self.run_cmd_expect_error(args, expect_stderr="redis unavailable")

    def test_ns_list(self):
        output = self.run_cmd(
            self._base_args() + ["ns-list"] + self._redis_args()
        )
        if NAMESPACE not in output:
            raise RuntimeError(f"namespace '{NAMESPACE}' not found in ns-list output\n{output}")
        return output

    def test_ns_update(self):
        return self.run_cmd(
            self._base_args()
            + ["ns-update", "--name", NAMESPACE, "--space-limit", "1073741824"]
            + self._redis_args()
        )

    # The CLI has no --eviction-policy flag; only space_limit rejection is covered. Eviction is covered by per-language SDK e2e.
    def test_ns_create_invalid_space_limit(self):
        bad_ns = f"{NAMESPACE}-badlimit"
        return self.run_cmd_expect_error(
            self._base_args()
            + ["ns-create", "--name", bad_ns, "--space-limit", "-1"]
            + self._redis_args(),
            expect_stderr="ns-create failed: status=5",
        )

    def test_ns_update_invalid_space_limit(self):
        return self.run_cmd_expect_error(
            self._base_args()
            + ["ns-update", "--name", NAMESPACE, "--space-limit", "-1"]
            + self._redis_args(),
            expect_stderr="ns-update failed: status=5",
        )

    def test_ns_reserved_colon(self):
        # Aone 87390464: ':' is reserved in namespaces; all ns CRUD rejects it.
        bad_ns = NAMESPACE + ":x"
        self.run_cmd_expect_error(
            self._base_args() + ["ns-create", "--name", bad_ns] + self._redis_args(),
            expect_stderr="ns-create failed: status=10012",
        )
        self.run_cmd_expect_error(
            self._base_args() + ["ns-get", "--name", bad_ns] + self._redis_args(),
            expect_stderr="lookup failed (status 10012)",
        )
        return self.run_cmd_expect_error(
            self._base_args() + ["ns-delete", "--name", bad_ns] + self._redis_args(),
            expect_stderr="ns-delete failed: status=10012",
        )

    def test_node_list(self):
        for attempt in range(15):
            output = self.run_cmd(
                self._base_args() + ["node-list"] + self._redis_args()
            )
            lines = [l for l in output.strip().splitlines()
                     if l and not l.startswith("NODE_ID") and not l.startswith("---")
                     and " nodes" not in l]
            if lines:
                break
            time.sleep(2)
        if not lines:
            raise RuntimeError(f"node-list returned no nodes after 30s\n{output}")
        first_fields = lines[0].split()
        if first_fields:
            self._node_id = first_fields[0]
        return output

    def test_node_list_wide(self):
        output = self.run_cmd(
            self._base_args() + ["node-list", "-o", "wide"] + self._redis_args()
        )
        header = output.splitlines()[0] if output.strip() else ""
        for col in ("REGION", "CLASS", "OPS_STATUS", "TRANSPORTS", "KVSTORE", "GRPC_ENDPOINT"):
            if col not in header:
                raise RuntimeError(f"-o wide: missing column '{col}' in header\n{output}")
        return output

    def test_node_list_json(self):
        output = self.run_cmd(
            self._base_args() + ["node-list", "-o", "json"] + self._redis_args()
        )
        for field in ('"node_id"', '"ops_status"', '"transports"', '"weight"', '"has_kvstore"',
                      '"grpc_endpoint"'):
            if field not in output:
                raise RuntimeError(f"-o json: missing field {field}\n{output}")
        try:
            json.loads(output)
        except ValueError as e:
            raise RuntimeError(f"-o json: output is not valid JSON: {e}\n{output}")
        return output

    def test_node_list_summary(self):
        output = self.run_cmd(
            self._base_args() + ["node-list"] + self._redis_args()
        )
        if "---" not in output or "nodes" not in output:
            raise RuntimeError(f"default output: missing summary line\n{output}")
        return output

    def test_node_list_tree(self):
        output = self.run_cmd(
            self._base_args() + ["node-list", "--tree"] + self._redis_args()
        )
        indented = [l for l in output.splitlines() if l.startswith("  ")]
        if not indented:
            raise RuntimeError(f"--tree: no indented lines (tree structure expected)\n{output}")
        return output

    def test_node_get(self):
        node_id = self._node_id
        if not node_id:
            raise RuntimeError("no node_id captured from node-list")
        output = self.run_cmd(
            self._base_args() + ["node-get", "--node-id", node_id] + self._redis_args()
        )
        for field in ("Kvstore:", "gRPC Endpoint:"):
            if field not in output:
                raise RuntimeError(f"node-get: missing '{field}' in output\n{output}")
        return output

    def _data_args(self):
        args = []
        if self.has_redis():
            args = ["--ns", NAMESPACE] + self._redis_args()
        else:
            args = ["--low-level"]
        if self.trace:
            args.append("--trace")
        return args

    def _trace_arg(self):
        return ["--trace"] if self.trace else []

    def test_put(self):
        return self.run_cmd(
            self._base_args()
            + ["put", "--key", KEY, "--value", VALUE]
            + self._data_args()
        )

    def test_get(self):
        output = self.run_cmd(
            self._base_args()
            + ["get", "--key", KEY]
            + self._data_args()
        )
        if VALUE not in output:
            raise RuntimeError(f"get output missing expected value\n{output}")
        return output

    def test_query(self):
        if self.has_redis():
            return self.run_cmd(
                self._base_args()
                + ["query", "--key", KEY, "--ns", NAMESPACE]
                + self._redis_args()
                + self._trace_arg()
            )
        # low-level defaults to UDS: shm ring existence query (same path as put/get --low-level).
        return self.run_cmd(
            self._base_args() + ["query", "--key", KEY, "--low-level"],
            check_output="status:       ok",
        )

    def test_query_grpc_tcp(self):
        # Explicit --grpc-tcp: QueryMeta RPC, same slot and code path as CPFS,
        # returns full metadata (total_size = value length).
        endpoint = os.environ.get("KVCS_E2E_GRPC_TCP", "")
        output = self.run_cmd(
            self._base_args()
            + ["query", "--key", KEY, "--low-level", "--grpc-tcp", endpoint]
        )
        for needle in ("status:       ok", f"total_size:   {len(VALUE)}"):
            if needle not in output:
                raise RuntimeError(f"expected '{needle}' in query --grpc-tcp output\n{output}")
        return output

    def test_mp_list(self):
        # ListMountpoints: kvcachestore-family slot identity; expected mountpoint ids parameterized by the mock backend.
        backend = os.environ.get("KVCS_E2E_BACKEND", "")
        expected = {"ekv": "mock://", "kvcachestore": "cpfs-mock-placeholder"}.get(backend)
        output = self.run_cmd(self._base_args() + ["mp-list"])
        if expected and expected not in output:
            raise RuntimeError(f"expected mountpoint '{expected}' in mp-list output\n{output}")
        return output

    def test_delete(self):
        return self.run_cmd(
            self._base_args()
            + ["delete", "--key", KEY]
            + self._data_args()
        )

    # Bug 85176129: an empty required-arg flag must not swallow the following
    # flag as its value. Fails during arg parsing, before any SDK/Redis call.
    def _put_data_args(self):
        if self.has_redis():
            return ["--ns", NAMESPACE] + self._redis_args()
        return ["--low-level"]

    def test_put_empty_value(self):
        # --ns must not become --value's argument.
        return self.run_cmd_expect_error(
            self._base_args() + ["put", "--key", KEY, "--value"] + self._put_data_args(),
            expect_stderr="--value is missing its argument",
        )

    def test_put_empty_key(self):
        # --value must not become --key's argument.
        return self.run_cmd_expect_error(
            self._base_args() + ["put", "--key", "--value", VALUE] + self._put_data_args(),
            expect_stderr="--key is missing its argument",
        )

    def test_put_reserved_colon(self):
        # ':' in namespaces is still rejected at the SDK entry
        # before any encoding/IO. Keys with ':' are allowed (existing
        # production keys contain ':').
        return self.run_cmd_expect_error(
            self._base_args()
            + ["put", "--key", KEY, "--value", VALUE, "--ns", NAMESPACE + ":x"]
            + self._redis_args(),
            expect_stderr="put failed: invalid_namespace",
        )

    def test_put_get_key_with_colon(self):
        # Positive roundtrip for the relaxed key charset: put+get with a
        # ':'-containing key must succeed, pinning the contract in case the
        # key-side guard ever comes back.
        self.run_cmd(
            self._base_args()
            + ["put", "--key", COLON_KEY, "--value", VALUE]
            + self._data_args()
        )
        output = self.run_cmd(
            self._base_args()
            + ["get", "--key", COLON_KEY]
            + self._data_args()
        )
        if VALUE not in output:
            raise RuntimeError(f"get output missing expected value\n{output}")
        return output

    # Guard is centralized, so it also protects control-plane options beyond key/value.
    def test_ns_create_empty_name(self):
        return self.run_cmd_expect_error(
            self._base_args()
            + ["ns-create", "--name", "--space-limit", "100"]
            + self._redis_args(),
            expect_stderr="--name is missing its argument",
        )

    def _bench_args(self):
        args = ["--ns", NAMESPACE]
        if self.has_redis():
            args += self._redis_args()
        else:
            args += ["--low-level"]
        return args

    def _bench_load_args(self):
        return [
            "--duration", BENCH_DURATION,
            "--batches", BENCH_BATCHES,
            "--batch-size", BENCH_BATCH_SIZE,
            "--warmup-keys", BENCH_WARMUP_KEYS,
        ]

    def test_bench_local_put(self):
        return self.run_cmd(
            self._base_args()
            + [
                "bench", "--op", "put",
                "--key-prefix", str(random.randint(0, 32767)),
                "--fail-on-error",
            ]
            + self._bench_load_args()
            + self._bench_args()
        )

    def test_bench_local_get(self):
        return self.run_cmd(
            self._base_args()
            + [
                "bench", "--op", "get",
                "--key-prefix", str(random.randint(0, 32767)),
                "--fail-on-error",
            ]
            + self._bench_load_args()
            + self._bench_args()
        )

    def test_bench_remote_put(self):
        return self.run_cmd(
            self._base_args()
            + [
                "bench", "--op", "put",
                "--key-prefix", str(random.randint(0, 32767)),
                "--fail-on-error",
                "--location", self.remote_location,
            ]
            + self._bench_load_args()
            + self._bench_args()
        )

    def test_bench_remote_get(self):
        return self.run_cmd(
            self._base_args()
            + [
                "bench", "--op", "get",
                "--key-prefix", str(random.randint(0, 32767)),
                "--fail-on-error",
                "--location", self.remote_location,
            ]
            + self._bench_load_args()
            + self._bench_args()
        )

    def test_ns_delete(self):
        return self.run_cmd(
            self._base_args() + ["ns-delete", "--name", NAMESPACE] + self._redis_args()
        )


    # ── Orchestration ───────────────────────────────────────────

    def run_all(self):
        self.run_case("stat", self.test_stat)
        self.run_case("mp-stat", self.test_mp_stat)
        self.run_case("list", self.test_list)
        self.run_case("errno-list", self.test_errno_list)
        self.run_case("errno-by-number", self.test_errno_by_number)
        self.run_case("errno-by-name", self.test_errno_by_name)
        self.run_case("errno-status", self.test_errno_status)
        self.run_case("errno-search", self.test_errno_search)
        self.run_case("errno-miss", self.test_errno_miss)
        self.run_case("errno-unknown-option", self.test_errno_unknown_option)
        self.run_case("errno-separator-needs-key", self.test_errno_separator_needs_key)

        if self.has_redis():
            self.run_case("list-pooled", self.test_list_pooled)
            # node-list first: retries until nodes register, acts as cluster-ready gate
            self.run_case("node-list", self.test_node_list)
            self.run_case("node-list-wide", self.test_node_list_wide)
            self.run_case("node-list-json", self.test_node_list_json)
            self.run_case("node-list-summary", self.test_node_list_summary)
            self.run_case("node-list-tree", self.test_node_list_tree)
            self.run_case("node-get", self.test_node_get)
            self.run_case("ns-create", self.test_ns_create)
            self.run_case("ns-create-duplicate", self.test_ns_create_duplicate)
            self.run_case("ns-create-invalid-limit", self.test_ns_create_invalid_space_limit)
            self.run_case("ns-create-empty-name", self.test_ns_create_empty_name)
            self.run_case("ns-get", self.test_ns_get)
            self.run_case("ns-get-not-found", self.test_ns_get_not_found)
            self.run_case("ns-get-redis-unavailable", self.test_ns_get_redis_unavailable)
            self.run_case("ns-list", self.test_ns_list)
            self.run_case("ns-update", self.test_ns_update)
            self.run_case("ns-update-invalid-limit", self.test_ns_update_invalid_space_limit)
            self.run_case("ns-reserved-colon", self.test_ns_reserved_colon)
        else:
            for name in [
                "list-pooled",
                "ns-create", "ns-create-duplicate", "ns-create-invalid-limit", "ns-create-empty-name",
                "ns-get", "ns-list", "ns-update",
                "ns-update-invalid-limit",
                "node-list", "node-list-wide", "node-list-json",
                "node-list-summary", "node-list-tree", "node-get",
            ]:
                self.skip_case(name, "requires --redis")

        self.run_case("put-empty-value", self.test_put_empty_value)
        self.run_case("put-empty-key", self.test_put_empty_key)

        if self.has_redis():
            self.run_case("put-reserved-colon", self.test_put_reserved_colon)
        else:
            self.skip_case("put-reserved-colon", "requires --redis")

        self.run_case("put", self.test_put)
        self.run_case("get", self.test_get)
        self.run_case("put-get-key-with-colon", self.test_put_get_key_with_colon)

        if self.has_redis():
            self.run_case("list-pooled-after-put", self.test_list_pooled_after_put)
            self.run_case("query", self.test_query)
        else:
            self.skip_case("list-pooled-after-put", "requires --redis")
            self.run_case("query", self.test_query)
            self.run_case("mp-list", self.test_mp_list)
            if os.environ.get("KVCS_E2E_GRPC_TCP"):
                self.run_case("query-grpc-tcp", self.test_query_grpc_tcp)
            else:
                self.skip_case("query-grpc-tcp", "requires KVCS_E2E_GRPC_TCP")

        self.run_case("delete", self.test_delete)

        self.run_case("bench-local-put", self.test_bench_local_put)
        self.run_case("bench-local-get", self.test_bench_local_get)

        if self.remote_location:
            self.run_case("bench-remote-put", self.test_bench_remote_put)
            self.run_case("bench-remote-get", self.test_bench_remote_get)
        else:
            self.skip_case("bench-remote-put", "requires --remote-location")
            self.skip_case("bench-remote-get", "requires --remote-location")

        if self.has_redis():
            self.run_case("ns-delete", self.test_ns_delete)

    # ── JUnit XML ───────────────────────────────────────────────

    def to_junit_xml(self):
        failed = sum(1 for r in self.results if r.status == "fail")
        skipped = sum(1 for r in self.results if r.status == "skip")
        total_time = sum(r.elapsed for r in self.results)

        suite = Element("testsuite", {
            "name": "kvcs-smoketest",
            "tests": str(len(self.results)),
            "failures": str(failed),
            "skipped": str(skipped),
            "time": f"{total_time:.3f}",
        })

        for r in self.results:
            tc = SubElement(suite, "testcase", {
                "name": r.name,
                "classname": "kvcs-smoketest",
                "time": f"{r.elapsed:.3f}",
            })
            if r.status == "fail":
                fail_el = SubElement(tc, "failure", {"message": r.message[:200]})
                fail_el.text = r.output
            elif r.status == "skip":
                SubElement(tc, "skipped", {"message": r.message})

        return suite

    def summary(self):
        passed = sum(1 for r in self.results if r.status == "pass")
        failed = sum(1 for r in self.results if r.status == "fail")
        skipped = sum(1 for r in self.results if r.status == "skip")
        total_time = sum(r.elapsed for r in self.results)
        color = GREEN if failed == 0 else RED
        banner(f"RESULT: {color}{passed} passed, {failed} failed, {skipped} skipped{RESET} in {total_time:.1f}s")
        return failed == 0


def main():
    parser = argparse.ArgumentParser(description="kvcs_cli smoketest with JUnit XML output")
    parser.add_argument("--redis", help="Redis endpoint (e.g. tcp://redis:6379)")
    parser.add_argument("--redis-password", help="Redis password")
    parser.add_argument("--remote-location", help="Remote EFC location for cross-node bench (e.g. kvcs-efc-2:22101)")
    parser.add_argument("--output", help="JUnit XML output file (omit to skip XML output)")
    parser.add_argument("--quiet", action="store_true", help="Suppress kvcs_cli command and output logging")
    parser.add_argument("--trace", action="store_true", help="Enable business-level latency tracing for put/get/delete/query")
    parser.add_argument("--kvcs-cli", default="/usr/bin/kvcs_cli", help="Path to kvcs_cli binary")
    args = parser.parse_args()

    st = SmokeTest(
        cli=args.kvcs_cli,
        redis=args.redis,
        redis_pw=args.redis_password,
        remote_location=args.remote_location,
        verbose=not args.quiet,
        trace=args.trace,
    )

    mode = "full" if args.redis else "low-level"
    banner(f"kvcs smoketest ({mode} mode)")

    st.run_all()

    if args.output:
        tree = ElementTree(st.to_junit_xml())
        tree.write(args.output, encoding="unicode", xml_declaration=True)
        log(f"JUnit XML written to {args.output}")

    ok = st.summary()
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
