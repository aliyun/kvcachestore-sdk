# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright contributors to the vLLM project
# Modified scaffolding: bounded queue waits and explicit cancellation/shutdown.
# Stock handlers originate in vLLM and vllm-project/vllm-ascend.
"""Wakeable transfer threads; retain stock handlers and completion ledgers."""

import logging
import queue
import threading

from vllm.distributed.kv_transfer.kv_connector.v1.mooncake.store.worker import (
    KVCacheStoreRecvingThread,
    KVCacheStoreSendingThread,
)

logger = logging.getLogger(__name__)


class WakeableQueue(queue.Queue):
    def __init__(self):
        super().__init__()
        self._local = threading.local()
        self.closed = False

    @property
    def completed_here(self):
        return getattr(self._local, "completed", 0)

    def task_done(self):
        super().task_done()
        self._local.completed = self.completed_here + 1

    def put(self, item, block=True, timeout=None):
        # Queue is unbounded. Use its own mutex to make close/put atomic.
        with self.not_full:
            if self.closed:
                raise RuntimeError("transfer queue is closed")
            self._put(item)
            self.unfinished_tasks += 1
            self.not_empty.notify()

    def close(self):
        with self.not_empty:
            self.closed = True
            self.not_empty.notify_all()


class WakeableThread:
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not isinstance(self.request_queue, WakeableQueue):
            self.request_queue = WakeableQueue()
        self._shutdown_event = threading.Event()

    def stop(self):
        self._shutdown_event.set()
        self.request_queue.close()

    def _cancel_request(self, request):
        if hasattr(self, "finish_store_job"):
            self.finish_store_job(request)
        else:
            blocks = [block for group in request.block_ids for block in group]
            self._report_load_error(request.req_id, blocks)
            self.set_finished_request(request.req_id)

    def run(self):
        self.ready_event.set()
        while True:
            try:
                request = self.request_queue.get(timeout=0.1)
            except queue.Empty:
                if self._shutdown_event.is_set():
                    return
                continue
            completed = self.request_queue.completed_here
            try:
                if request is None:
                    continue
                if self._shutdown_event.is_set():
                    self._cancel_request(request)
                else:
                    self._handle_request(request)
            except Exception:
                logger.exception("Error in %s", self.name)
                # Most stock handlers own completion in a finally. Handle only
                # pre-handler/early exceptions that have not retired the queue item.
                if (
                    request is not None
                    and self.request_queue.completed_here == completed
                ):
                    self._cancel_request(request)
            finally:
                if self.request_queue.completed_here == completed:
                    self.request_queue.task_done()


class StagedSendingThread(WakeableThread, KVCacheStoreSendingThread):
    pass


class StagedRecvingThread(WakeableThread, KVCacheStoreRecvingThread):
    pass
