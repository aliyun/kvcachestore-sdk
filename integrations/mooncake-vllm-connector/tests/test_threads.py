# SPDX-License-Identifier: Apache-2.0
import ctypes
import threading
import time
from types import SimpleNamespace

import pytest


def wait_queue(queue, timeout=2):
    with queue.all_tasks_done:
        deadline = time.monotonic() + timeout
        while queue.unfinished_tasks:
            remaining = deadline - time.monotonic()
            assert remaining > 0, "queue item was not retired"
            queue.all_tasks_done.wait(remaining)


def database(api, address):
    metadata = api.layout.KeyMetadata("model", 0, 0, 0, 0)
    db = api.data.ChunkedTokenDatabase(metadata, 4)
    db.set_kv_caches_base_addr([address])
    db.set_block_len([4])
    return db


def request():
    return SimpleNamespace(
        req_id="req",
        block_ids=[[0, 1]],
        block_hashes=[b"aaaa", b"bbbb"],
        load_spec=SimpleNamespace(
            token_len=8, vllm_cached_tokens=0, tail_key_boundaries=[]
        ),
        token_len_chunk=8,
        current_event=None,
        token_ids=None,
        token_ids_start=0,
        store_job_id=19,
        boundary_puts=[],
        prefill_end_tokens=None,
    )


def receiver(api, session, hma=False):
    address = session.region(b"XXXXXXXX")
    db = database(api, address)
    coord = SimpleNamespace(load_mask=lambda hashes, length: [[True, True]])
    ready = threading.Event()
    thread = api.threads.StagedRecvingThread(
        session.store, coord, [db], 4, 0, ready, is_hma_required=hma
    )
    return thread, db, address, ready


@pytest.mark.parametrize("status", ["ok", "short", "timeout", "miss"])
@pytest.mark.parametrize("hma", [False, True])
def test_real_stock_receive_handler_reports_completion_and_failure(
    stock_api, session, status, hma
):
    thread, db, address, ready = receiver(stock_api, session, hma)
    keys = [db.store_layout.key_for(0, value) for value in (b"aaaa", b"bbbb")]
    session.native.objects.update(dict(zip(keys, (b"data", b"more"))))
    if status == "short":
        session.native.get_result = [4, 3]
    elif status == "timeout":
        session.native.get_result = [-901, -901]
    elif status == "miss":
        del session.native.objects[keys[1]]
    thread.start()
    assert ready.wait(2)
    thread.add_request(request())
    wait_queue(thread.request_queue)
    assert thread.get_and_clear_finished_requests() == {"req"}
    if status == "ok":
        assert ctypes.string_at(address, 8) == b"datamore"
        assert thread.get_and_clear_failed_requests() == set()
    elif hma:
        assert thread.get_and_clear_failed_requests() == {"req"}
    else:
        expected = {1} if status == "miss" else {0, 1}
        assert thread.get_and_clear_block_ids_with_load_errors() == expected
    thread.stop()
    thread.join(2)
    assert not thread.is_alive()


@pytest.mark.parametrize("failure", [False, True])
def test_real_stock_sending_handler_retains_job_completion_protocol(
    stock_api, session, failure
):
    address = session.region(b"datamore")
    db = database(stock_api, address)
    coord = SimpleNamespace(
        lcm_block_size=4, store_mask=lambda *a, **kw: [[True, True]]
    )
    thread = stock_api.threads.StagedSendingThread(
        session.store,
        coord,
        [db],
        4,
        0,
        [1],
        "kv_both",
        threading.Event(),
        replicate_config=SimpleNamespace(),
    )
    if failure:
        session.native.put_result = [-901, -901]
    thread.start()
    thread.add_request(request())
    wait_queue(thread.request_queue)
    assert thread.take_completed_saves() == {19: 1}
    assert thread.take_completed_saves() == {}
    if failure:
        assert thread._saved_offset.get("req", 0) == 0
        assert session.store.state == "quarantined"
    else:
        assert thread._saved_offset["req"] == 8
        assert len(session.native.put_calls) == 1
        assert session.native.put_calls[0][2] == [[4], [4]]
    thread.stop()
    thread.join(2)
    assert not thread.is_alive()


def test_shutdown_wakes_idle_receiver(stock_api, session):
    thread, _, _, ready = receiver(stock_api, session)
    thread.start()
    assert ready.wait(2)
    thread.stop()
    thread.join(1)
    assert not thread.is_alive()
    with pytest.raises(RuntimeError):
        thread.add_request(request())


def test_shutdown_cancels_queued_receive_and_reports_hma_failure(stock_api, session):
    thread, _, _, _ = receiver(stock_api, session, hma=True)
    thread.add_request(request())
    thread.stop()
    thread.start()
    wait_queue(thread.request_queue)
    thread.join(2)
    assert thread.get_and_clear_finished_requests() == {"req"}
    assert thread.get_and_clear_failed_requests() == {"req"}
    assert session.native.get_calls == []
    assert not thread.is_alive()


def test_shutdown_cancels_queued_save_and_retires_exactly_once(stock_api, session):
    thread = stock_api.threads.StagedSendingThread(
        session.store,
        SimpleNamespace(),
        [],
        4,
        0,
        [],
        "kv_both",
        threading.Event(),
        replicate_config=SimpleNamespace(),
    )
    thread.add_request(request())
    thread.stop()
    thread.start()
    wait_queue(thread.request_queue)
    thread.join(2)
    assert thread.take_completed_saves() == {19: 1}
    assert session.native.put_calls == []
    assert not thread.is_alive()


def test_unexpected_early_handler_failure_does_not_hang_queue(stock_api, session):
    thread, _, _, ready = receiver(stock_api, session)
    malformed = request()
    malformed.load_spec = None  # Fails before stock handler's transfer try block.
    thread.start()
    assert ready.wait(2)
    thread.add_request(malformed)
    wait_queue(thread.request_queue)
    assert thread.get_and_clear_finished_requests() == {"req"}
    assert thread.get_and_clear_block_ids_with_load_errors() == {0, 1}
    thread.stop()
    thread.join(2)


def test_worker_starts_and_joins_actual_transfer_threads(stock_api, session):
    from api_support import FakeTensor, configs

    config, cache = configs()
    stock_api.monkeypatch.setattr(
        stock_api.worker.StagedStore, "create", lambda cfg: session.store
    )
    worker = stock_api.worker.MooncakeDummyWorker(config, cache)
    buffer = (ctypes.c_ubyte * 8)(*range(8))
    worker.register_kv_caches({"layer": FakeTensor(buffer)})
    assert worker.kv_send_thread.is_alive()
    assert len(worker.kv_recv_threads) == 1 and worker.kv_recv_threads[0].is_alive()
    worker.close()
    assert not worker.kv_send_thread.is_alive()
    assert not worker.kv_recv_threads[0].is_alive()
    assert session.native.close_calls == 1
    assert len(session.allocator.freed) == 2
