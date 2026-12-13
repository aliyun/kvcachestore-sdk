import argparse
import ctypes
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from importlib import metadata
from pathlib import Path

_RETAINED = []


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def http_open(url, *, timeout, data=None):
    require(urllib.parse.urlsplit(url).scheme in ("http", "https"), "HTTP URL required")
    # No file/custom schemes, redirects or environment proxies for acceptance traffic.
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    opener.addheaders = [("Content-Type", "application/json")]
    return opener.open(url, data=data, timeout=timeout)


def counter(url, name):
    with http_open(url, timeout=5) as response:
        text = response.read().decode()
    matches = re.findall(
        rf"^{re.escape(name)}(?:\{{[^\n]*\}})?\s+([0-9.eE+-]+)\s*$", text, re.MULTILINE
    )
    if not matches:
        raise RuntimeError(
            f"Counter {name} is absent from the supplied metrics endpoint"
        )
    return sum(float(value) for value in matches)


def run_engine(command, env, endpoint, payload, metrics=None):
    with tempfile.TemporaryFile() as log:
        process = subprocess.Popen(
            ["/bin/bash", *command],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        clean_exit = False
        try:
            deadline = time.monotonic() + 600
            while True:
                if process.poll() is not None:
                    raise RuntimeError("Engine exited before readiness")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError("Engine startup deadline exceeded")
                try:
                    with http_open(
                        endpoint + "/health", timeout=min(5, remaining)
                    ) as response:
                        if response.status == 200:
                            break
                except (urllib.error.URLError, OSError):
                    pass
                try:
                    process.wait(timeout=min(1, remaining))
                except subprocess.TimeoutExpired:
                    continue
                raise RuntimeError("Engine exited before readiness")
            if time.monotonic() >= deadline or process.poll() is not None:
                raise RuntimeError("Engine was not ready within startup deadline")
            # Exclude SGLang's store-initialization warmup GETs from restart evidence.
            if metrics is not None:
                url, get_name, byte_name = metrics
                before_get, before_bytes = (
                    counter(url, get_name),
                    counter(url, byte_name),
                )
            route = "/v1/completions" if "prompt" in payload else "/generate"
            with http_open(
                endpoint + route, data=json.dumps(payload).encode(), timeout=120
            ) as response:
                if response.status != 200:
                    raise RuntimeError("Inference HTTP request failed")
                result = json.load(response)
            text = (
                result["choices"][0]["text"] if "prompt" in payload else result["text"]
            )
            if not isinstance(text, str) or not text.strip():
                raise RuntimeError("Inference returned empty text")
            deltas = None
            if metrics is not None:
                deltas = (
                    counter(url, get_name) - before_get,
                    counter(url, byte_name) - before_bytes,
                )
            if process.poll() is not None:
                raise RuntimeError("Engine exited before graceful shutdown")
            process.terminate()
            if process.wait(timeout=60) != 0:
                raise RuntimeError("Engine did not exit cleanly")
            clean_exit = True
            return deltas
        finally:
            try:
                if not clean_exit:
                    # The new session confines cleanup to this engine and its workers.
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        pass
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait(timeout=10)
            finally:
                log.seek(0, os.SEEK_END)
                log.seek(max(0, log.tell() - 65536))
                sys.stderr.write(log.read().decode(errors="replace"))


def engine_acceptance(args):
    from transformers import AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(args.model_path, local_files_only=True)
    tokens = tokenizer.encode(
        "Describe the following quiet landscape. "
        + "The amber meadow borders a calm river under a clear sky. " * 256,
        add_special_tokens=False,
    )[:1024]
    if len(tokens) != 1024:
        raise RuntimeError("Acceptance prompt must contain 1024 tokens")
    prefix = "kvcs-engine-acceptance-" + uuid.uuid4().hex
    env = os.environ.copy()
    env.update(
        MODEL=args.model_path,
        REAL_CLIENT_ADDRESS=args.real_client_address,
        PYTHON=sys.executable,
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        MOONCAKE_CACHE_PREFIX=prefix,
        MOONCAKE_LOCAL_BUFFER_SIZE=str(16 * 1024 * 1024),
        MOONCAKE_READ_BUFFER_SIZE=str(128 * 1024 * 1024),
        MOONCAKE_WRITE_BUFFER_SIZE=str(128 * 1024 * 1024),
    )
    delivery = Path(args.delivery_dir).resolve(strict=True)
    if args.framework == "vllm":
        if env.get("VLLM_IMAGE_TAG") != "v0.34.0-x86_64":
            raise RuntimeError("Set VLLM_IMAGE_TAG to the actual stock image tag")
        command = [
            str(delivery / "launch.sh"),
            "--tensor-parallel-size",
            "1",
            "--max-model-len",
            "4096",
            "--max-num-seqs",
            "1",
            "--gpu-memory-utilization",
            "0.5",
        ]
        payload = {
            "model": args.model_path,
            "prompt": tokens,
            "max_tokens": 2,
            "temperature": 0,
        }
    else:
        # Stock /health otherwise generates, adding requests beyond this check's two.
        env["SGLANG_ENABLE_HEALTH_ENDPOINT_GENERATION"] = "false"
        command = [
            str(delivery / "launch-sglang.sh"),
            "--tp-size",
            "1",
            "--context-length",
            "4096",
            "--max-running-requests",
            "1",
            "--mem-fraction-static",
            "0.5",
            "--hicache-size",
            "1",
            "--skip-server-warmup",
            "--hicache-storage-backend-extra-config",
            json.dumps(
                {
                    "extra_backend_tag": prefix,
                    "standalone_storage": True,
                    "client_server_address": args.real_client_address,
                    "check_server": False,
                    "global_segment_size": 0,
                }
            ),
        ]
        payload = {
            "input_ids": tokens,
            "sampling_params": {"max_new_tokens": 2, "temperature": 0},
        }
    for lifetime in range(2):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        deltas = run_engine(
            [*command, "--host", "127.0.0.1", "--port", str(port)],
            env,
            f"http://127.0.0.1:{port}",
            payload,
            (args.metrics_url, args.get_counter, args.bytes_counter)
            if lifetime
            else None,
        )
    get_delta, byte_delta = deltas
    if get_delta <= 0 or byte_delta <= 0:
        raise RuntimeError("Second engine lacks physical KVCS GET/bytes evidence")
    return {
        "engine_initialization": "passed",
        "inference": "passed",
        "engine_shutdown": "passed",
        "engine_restart_read": "passed",
        "engine_restart_kvcs_get_delta": get_delta,
        "engine_restart_kvcs_byte_delta": byte_delta,
        "engine_cache_prefix": prefix,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("framework", choices=("vllm", "sglang"))
    parser.add_argument("--real-client-address", required=True)
    parser.add_argument("--metrics-url", required=True)
    parser.add_argument("--get-counter", required=True)
    parser.add_argument("--bytes-counter", required=True)
    parser.add_argument("--gpu", action="store_true")
    parser.add_argument("--model-path")
    parser.add_argument("--delivery-dir", type=Path, required=True)
    args = parser.parse_args()
    if args.gpu and (not args.model_path or not Path(args.model_path).is_dir()):
        parser.error(
            "--gpu requires --model-path pointing to an existing local directory"
        )
    expected = {"vllm": "0.34.0", "sglang": "0.5.20"}[args.framework]
    require(
        metadata.version(args.framework).split("+")[0] == expected,
        "Stock framework version required",
    )
    from mooncake.store import MooncakeDistributedStore, MooncakeHostMemAllocator

    if args.framework == "vllm":
        from mooncake_vllm_connector.connector import MooncakeDummyConnector
        from vllm.config.kv_transfer import KVTransferConfig
        from vllm.distributed.kv_transfer.kv_connector.factory import KVConnectorFactory

        config = KVTransferConfig(
            kv_connector="MooncakeDummyConnector",
            kv_connector_module_path="mooncake_vllm_connector.connector",
            kv_role="kv_both",
        )
        require(
            KVConnectorFactory.get_connector_class(config) is MooncakeDummyConnector,
            "Connector factory mismatch",
        )
        require(
            not MooncakeDummyConnector.supports_reset_cache(config),
            "Reset must remain unsupported",
        )
        require(
            not MooncakeDummyConnector.supports_sleep_mode(config),
            "Sleep must remain unsupported",
        )
    else:
        from mooncake_sglang_backend.backend import MooncakeKvcsHiCacheBackend
        from sglang.srt.mem_cache.storage.mooncake_store.mooncake_store import (
            MooncakeStore,
        )

        require(
            metadata.version("mooncake-sglang-backend") == "0.1.0",
            "Matching SGLang backend required",
        )
        require(
            issubclass(MooncakeKvcsHiCacheBackend, MooncakeStore),
            "Stock HiCache inheritance required",
        )
    if args.gpu:
        import torch

        require(torch.cuda.is_available(), "An actual GPU is required; no mock or skip")
    prefix = "kvcs-acceptance-" + uuid.uuid4().hex + "@"
    key = prefix + "payload"
    payload = bytes(range(256)) * 4
    before_get, before_bytes = (
        counter(args.metrics_url, args.get_counter),
        counter(args.metrics_url, args.bytes_counter),
    )
    for writing in (True, False):
        native, allocator = MooncakeDistributedStore(), MooncakeHostMemAllocator()
        retained = (native, allocator)
        _RETAINED.append(retained)
        require(
            type(native.safe_close_supported) is bool, "Invalid safe-close capability"
        )
        require(
            native.setup_dummy(0, 16 * 1024 * 1024, args.real_client_address) == 0,
            "Native setup failed",
        )
        require(native.safe_close_supported is True, "Safe close required")
        require(
            native.register_key_prefixes([prefix]) == 0, "Prefix registration failed"
        )
        address = int(allocator.alloc(len(payload)))
        require(address > 0, "SHM allocation failed")
        require(
            native.register_buffer(address, len(payload)) == 0,
            "Buffer registration failed",
        )
        try:
            if writing:
                ctypes.memmove(address, payload, len(payload))
                require(
                    native.batch_put_from_multi_buffers(
                        [key], [[address]], [[len(payload)]]
                    )
                    == [0],
                    "Native PUT failed",
                )
            else:
                require(native.batch_is_exist([key]) == [1], "Native key missing")
                require(
                    native.batch_get_into_multi_buffers(
                        [key], [[address]], [[len(payload)]]
                    )
                    == [len(payload)],
                    "Native GET length mismatch",
                )
                require(
                    ctypes.string_at(address, len(payload)) == payload,
                    "Native payload mismatch",
                )
        finally:
            if native.close() == 0:
                allocator.free(address)
                _RETAINED.remove(retained)
            else:
                raise RuntimeError(
                    "Close was not acknowledged; retain caller-owned SHM"
                )
    get_delta = counter(args.metrics_url, args.get_counter) - before_get
    byte_delta = counter(args.metrics_url, args.bytes_counter) - before_bytes
    require(
        get_delta > 0 and byte_delta >= len(payload),
        "Native bytes matched, but physical KVCS GET/bytes evidence is missing",
    )
    result = {
        "framework": args.framework,
        "version": expected,
        "native_roundtrip": "passed",
        "prefix_registration": "passed",
        "safe_close": "passed",
        "kvcs_get_delta": get_delta,
        "kvcs_byte_delta": byte_delta,
        "engine_initialization": "not_run",
        "inference": "not_run",
        "engine_shutdown": "not_run",
        "engine_restart_read": "not_run",
        "restart_recovery": "not_run",
    }
    if args.gpu:
        result.update(engine_acceptance(args))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
