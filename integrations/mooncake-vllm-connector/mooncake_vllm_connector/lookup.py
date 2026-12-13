# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright contributors to the vLLM project
# Adapted vLLM lookup lifecycle: owner-thread shutdown; no shared-store reset.
"""Stock lookup wire protocol, with a wakeable owner-thread socket lifetime."""

import os
import threading

import zmq
from vllm.distributed.kv_transfer.kv_connector.v1.mooncake.store import worker as stock
from vllm.distributed.kv_transfer.kv_connector.v1.mooncake.store.protocol import (
    LOOKUP_MSG,
    RESP_ERR,
    encode_lookup_response,
)


class _LookupClosed(RuntimeError):
    pass


class LookupClient:
    def __init__(self, client):
        self._client = client
        self._executor = client.executor
        self._state_lock = threading.Lock()
        self._closing = False
        self._closed = threading.Event()
        self._futures = set()
        # Adopt the scheduler's stock socket and gate its existing executor.
        client.executor = self

    def submit(self, fn, *args, **kwargs):
        with self._state_lock:
            if self._closing:
                raise _LookupClosed("lookup client is closing")
            future = self._executor.submit(fn, *args, **kwargs)
            self._futures.add(future)
        future.add_done_callback(self._forget_future)
        return future

    def _forget_future(self, future):
        with self._state_lock:
            self._futures.discard(future)

    def lookup(self, req_id, num_tokens, block_hashes, non_block=False):
        with self._state_lock:
            closing = self._closing
        if not closing:
            try:
                return self._client.lookup(
                    req_id, num_tokens, block_hashes, non_block=non_block
                )
            except _LookupClosed:
                pass
        return stock.MooncakeLookupResult(0)

    def prefetch(self, req_id, num_tokens, block_hashes):
        with self._state_lock:
            closing = self._closing
        if closing:
            return False
        return self._client.prefetch(req_id, num_tokens, block_hashes)

    def discard(self, req_id):
        self._client.discard(req_id)

    def reset(self):
        return False

    def _close_socket(self):
        try:
            self._client.socket.close(linger=0)
        finally:
            self._client.ctx.term()

    def close(self):
        with self._state_lock:
            closing = self._closing
            self._closing = True
            futures = tuple(self._futures)
        if closing:
            self._closed.wait()
            return
        try:
            for future in futures:
                future.cancel()
            # FIFO on the single RPC owner: active calls finish before teardown.
            self._executor.submit(self._close_socket).result()
        finally:
            try:
                self._executor.shutdown(wait=True, cancel_futures=True)
            finally:
                self._closed.set()


class LookupServer:
    def __init__(self, worker, config):
        self.worker = worker
        self.path = stock.get_zmq_rpc_path_lookup(config)
        self._stop_event = threading.Event()
        self._ready = threading.Event()
        self.error = None
        self.thread = threading.Thread(
            target=self._run, daemon=True, name="MooncakeDummyLookup"
        )
        self.thread.start()
        if not self._ready.wait(5):
            self._stop_event.set()
            raise RuntimeError("lookup startup timed out")
        if self.error is not None:
            raise RuntimeError("lookup startup failed") from self.error

    def _run(self):
        context, sock = None, None
        ipc_path = self.path.removeprefix("ipc://")
        try:
            context = zmq.Context()
            if os.path.exists(ipc_path):
                os.unlink(ipc_path)
            sock = stock.make_zmq_socket(context, self.path, zmq.REP, bind=True)
            self._ready.set()
            while not self._stop_event.is_set():
                if not sock.poll(100):
                    continue
                frames = sock.recv_multipart(copy=False)
                try:
                    if bytes(frames[0]) != LOOKUP_MSG:
                        sock.send(RESP_ERR)  # RESET is deliberately unsupported.
                        continue
                    num_tokens = int.from_bytes(frames[1], "big")
                    hash_len = int.from_bytes(frames[2], "big")
                    hashes = stock.BlobBlockHashes(frames[3].buffer, hash_len)
                    result = self.worker.lookup(num_tokens, hashes)
                    sock.send(encode_lookup_response(result))
                except Exception:
                    sock.send(RESP_ERR)
        except Exception as exc:
            self.error = exc
        finally:
            self._ready.set()
            if sock is not None:
                sock.close(linger=0)
            if context is not None:
                context.term()
            if os.path.exists(ipc_path):
                os.unlink(ipc_path)

    def close(self, timeout=5.0):
        self._stop_event.set()
        self.thread.join(timeout)
        return not self.thread.is_alive()
