# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright contributors to the vLLM project
# Modified from vLLM 0.34.0 (62d4bc3): constructor, registration and saves.
# Stock constructor is NEVER invoked.
"""Reuse stock layouts, coordinator, token DBs and all transfer protocols."""

import copy
import threading
import time

from vllm.distributed.kv_transfer.kv_connector.v1.mooncake.store import worker as stock

from . import __version__
from .config import DummyConfig
from .lookup import LookupServer
from .store import StagedStore
from .threads import StagedRecvingThread, StagedSendingThread, WakeableQueue


def resolve_cache_prefix(vllm_config, config):
    # Preserve stock auto build/model/cache identity without mutating caller config.
    cloned = copy.copy(vllm_config)
    cloned.kv_transfer_config = copy.copy(vllm_config.kv_transfer_config)
    cloned.kv_transfer_config.kv_connector_extra_config = dict(
        vllm_config.kv_transfer_config.kv_connector_extra_config,
        cache_prefix=config.cache_prefix,
    )
    return f"{stock._resolve_cache_prefix(cloned)}:dummy-{__version__}"


class MooncakeDummyWorker(stock.MooncakeStoreWorker):
    def __init__(self, vllm_config, kv_cache_config):
        extra = vllm_config.kv_transfer_config.kv_connector_extra_config
        config = DummyConfig.from_extra(extra)
        model, parallel = vllm_config.model_config, vllm_config.parallel_config
        if getattr(model, "enable_sleep_mode", False):
            raise ValueError("MooncakeDummyConnector does not support sleep mode")
        cache_prefix = resolve_cache_prefix(vllm_config, config)
        self.store = None
        self.lookup_server = None
        self.kv_send_thread = None
        self.kv_recv_threads = []
        self.recv_request_queue = WakeableQueue()
        self._close_lock = threading.Lock()
        self._closed = False
        self._registered = False
        self._cache_owners = None
        self._save_device = None
        self._mem_pool = None
        self.dp_rank = parallel.data_parallel_index
        self.tp_rank = stock.get_tensor_model_parallel_rank()
        self.tp_size = stock.get_tensor_model_parallel_world_size()
        self.pp_size = parallel.pipeline_parallel_size
        self.pcp_size = stock.get_pcp_group().world_size
        self.pcp_rank = stock.get_pcp_group().rank_in_group if self.pcp_size > 1 else 0
        self.pp_rank = (parallel.rank // (self.tp_size * self.pcp_size)) % self.pp_size
        self.dcp_size = stock.get_dcp_group().world_size
        self.dcp_rank = stock.get_dcp_group().rank_in_group if self.dcp_size > 1 else 0
        self.kv_role = vllm_config.kv_transfer_config.kv_role
        self.save_decode_cache = extra.get("save_decode_cache", False)
        self.can_put = (
            self.kv_role in ("kv_producer", "kv_both") or self.save_decode_cache
        )
        self.load_async = True
        self._capacity_only = (
            self.kv_role == "kv_consumer"
            and not extra.get("enable_lookup", True)
            and not self.can_put
        )
        self.cache_config = vllm_config.cache_config
        self._is_hma_required = len(kv_cache_config.kv_cache_groups) > 1
        self.block_size, self.hash_block_size = stock.resolve_kv_cache_block_sizes(
            kv_cache_config, vllm_config
        )
        self.num_layers = model.get_num_layers(parallel)
        self.num_kv_head = model.get_total_num_kv_heads()
        self.preferred_segment = stock.rdma_utils.get_configured_preferred_segment(
            extra
        )
        from mooncake.store import ReplicateConfig

        self.store_replicate_config = ReplicateConfig()
        if self.preferred_segment is not None:
            self.store_replicate_config.preferred_segment = self.preferred_segment
        self.enable_group_semantics = (
            str(extra.get("enable_group_semantics", False)).lower() == "true"
        )
        self._supports_group_ids = stock._replicate_config_supports_group_ids(
            ReplicateConfig, self.store_replicate_config
        )
        # The facade splits complete objects by its own independent arena budgets.
        self.disk_offload_buffer_budget_bytes = None
        event_config = vllm_config.kv_events_config
        self.enable_kv_events = bool(
            event_config and event_config.enable_kv_cache_events
        )
        self.num_recv_threads = max(1, stock.envs.VLLM_MOONCAKE_LOAD_RECV_THREADS)
        self._device_regions = {}  # Local only, never native RDMA registration.
        self._released_regions = set()
        self.finished_store_req = set()
        self._kv_connector_stats_lock = threading.Lock()
        self.kv_connector_stats = stock.MooncakeStoreConnectorStats()
        self._kv_cache_config = kv_cache_config
        self.token_dbs = []
        self._selective_lease = None
        if not self._capacity_only:
            if (
                self.save_decode_cache
                and kv_cache_config.has_mamba_layers
                and kv_cache_config.prefix_cache_retention_interval == 0
            ):
                kv_cache_config.prefix_cache_retention_interval = self.block_size
            self.coord = stock.MooncakeStoreCoordinator.from_kv_cache_config(
                kv_cache_config, vllm_config, self.block_size, self.hash_block_size
            )
            self._kv_cache_groups = self.coord.kv_cache_groups
            self._group_tp_replication_factors = (
                self._compute_group_tp_replication_factors()
            )
            self.store_tp_size, namespace, plans = self._select_store_layout(extra)
            metadata = stock.KeyMetadata(
                model_name=model.model.rstrip("/").split("/")[-1],
                tp_rank=self.tp_rank,
                pcp_rank=self.pcp_rank,
                dcp_rank=self.dcp_rank,
                pp_rank=self.pp_rank,
                cache_prefix=cache_prefix,
                store_namespace=namespace,
            )
            self.token_dbs = self._build_token_databases(metadata, plans)
            self._init_lookup_key_prefixes()
        try:
            self.store = StagedStore.create(config)
            if not self._capacity_only:
                prefixes = sorted(
                    {
                        prefix + "@"
                        for group in self._lookup_key_prefixes
                        for prefix in group
                    }
                )
                self.store.register_key_prefixes(prefixes)
            if (
                not self._capacity_only
                and stock.envs.VLLM_MOONCAKE_STORE_SELECTIVE_LEASE
            ):
                self._selective_lease = stock.SelectiveLookupLease(
                    self.store,
                    self.token_dbs,
                    self._kv_cache_groups,
                    self._lookup_key_prefixes,
                    self._record_kv_connector_operation,
                )
            # Start only after coordinator/token DBs are ready.
            if parallel.rank == 0:
                self.lookup_server = LookupServer(self, vllm_config)
        except BaseException:
            self.close()
            raise

    def get_mem_pool_context(self):
        return None

    def register_kv_caches(self, kv_caches):
        if self._capacity_only or not kv_caches:
            return
        if self._registered or self._closed:
            raise RuntimeError("KV cache registration is single-use")
        self._cache_owners = kv_caches
        self.num_blocks = self._kv_cache_config.num_blocks
        use_group_regions = self._kv_cache_config.hisparse_host_num_blocks is not None

        def views(value):
            return value if isinstance(value, list) else [value]

        # Keep full raw storage (including packed bytes, scales and padding),
        # even when the transfer layout exposes only slices of a layer.
        for value in kv_caches.values():
            for tensor in views(value):
                storage = tensor.untyped_storage()
                base, size = storage.data_ptr(), storage.nbytes()
                self.store.regions.add(base, size, tensor, tensor.device)
                if str(tensor.device).split(":", 1)[0] == "cuda":
                    self._save_device = tensor.device
                if str(tensor.device) != "cpu":
                    self._device_regions[base] = size
        if not use_group_regions:
            names = {
                name for group in self._kv_cache_groups for name in group.layer_names
            }
            by_layer = {
                name: [
                    stock.group_kernel_blocks(view, self.num_blocks)
                    for view in views(value)
                ]
                for name, value in kv_caches.items()
                if name in names
            }
            tensors = [tensor for values in by_layer.values() for tensor in values]
            for group_id, (group, db) in enumerate(
                zip(self._kv_cache_groups, self.token_dbs, strict=True)
            ):
                group_views = [
                    by_layer[name] for name in group.layer_names if name in by_layer
                ]
                if self.store_tp_size is not None:
                    if len(group_views) != len(group.layer_names):
                        raise ValueError(
                            f"Missing KV tensors for TP-shared group {group_id}"
                        )
                    group_tensors = [values[0] for values in group_views]
                else:
                    group_tensors = [
                        tensor for values in group_views for tensor in values
                    ]
                db.store_layout.register_kv_caches(
                    group_tensors or tensors, self.num_blocks
                )
        else:
            registered = {}
            for group, db in zip(self._kv_cache_groups, self.token_dbs, strict=True):
                missing = [name for name in group.layer_names if name not in kv_caches]
                if missing:
                    raise ValueError(f"Missing transferable KV tensors: {missing}")
                seen, addrs, lengths = set(), [], []
                for name in group.layer_names:
                    tensor = views(kv_caches[name])[0]
                    num_blocks = (
                        self._kv_cache_config.hisparse_host_num_blocks
                        if group.host_resident
                        else self.num_blocks
                    )
                    tensor = stock.group_kernel_blocks(tensor, num_blocks)
                    storage = tensor.untyped_storage()
                    base = (
                        tensor.data_ptr() if group.host_resident else storage.data_ptr()
                    )
                    size = tensor.nbytes if group.host_resident else storage.nbytes()
                    if size % num_blocks:
                        raise ValueError(
                            "KV region is not divisible by its block count"
                        )
                    if base in registered and registered[base] != size:
                        raise ValueError("inconsistent KV region sizes")
                    registered[base] = size
                    if not stock.is_non_overlapping_and_dense(tensor[0]):
                        regions = []
                        for head_index in range(tensor.shape[1]):
                            head = tensor[:, head_index]
                            if not stock.is_non_overlapping_and_dense(head[0]):
                                raise ValueError("non-dense head block")
                            regions.append(
                                (head.data_ptr(), head.stride(0) * head.element_size())
                            )
                    elif tensor.stride(0) * tensor.element_size() * num_blocks == size:
                        regions = [(base, size // num_blocks)]
                    else:
                        regions = [
                            (
                                tensor.data_ptr(),
                                tensor.stride(0) * tensor.element_size(),
                            )
                        ]
                    for address, length in regions:
                        if address not in seen:
                            seen.add(address)
                            addrs.append(address)
                            lengths.append(length)
                db.set_kv_caches_base_addr(addrs)
                db.set_block_len(lengths)
        self._registered = True
        try:
            self._start_threads()
        except BaseException:
            self.close()
            raise

    def _start_threads(self):
        participates = [
            group.kv_cache_spec.prefix_cacheable for group in self._kv_cache_groups
        ]
        if self.can_put:
            ready = threading.Event()
            self.kv_send_thread = StagedSendingThread(
                self.store,
                self.coord,
                self.token_dbs,
                self.block_size,
                self.tp_rank,
                self._group_tp_replication_factors,
                self.kv_role,
                ready,
                self.enable_kv_events,
                self.store_replicate_config,
                enable_group_semantics=self.enable_group_semantics,
                supports_group_ids=self._supports_group_ids,
                record_operation=self._record_kv_connector_operation,
                group_participates=participates,
            )
            self.kv_send_thread.start()
            if not ready.wait(5):
                raise RuntimeError("send thread startup timed out")
        for index in range(self.num_recv_threads):
            ready = threading.Event()
            thread = StagedRecvingThread(
                self.store,
                self.coord,
                self.token_dbs,
                self.block_size,
                self.tp_rank,
                ready,
                disk_offload_buffer_budget_bytes=None,
                record_operation=self._record_kv_connector_operation,
                request_queue=self.recv_request_queue,
                group_participates=participates,
                is_hma_required=self._is_hma_required,
            )
            thread.name = f"MooncakeDummyRecv-{index}"
            self.kv_recv_threads.append(thread)
            thread.start()
            if not ready.wait(5):
                raise RuntimeError("receive thread startup timed out")

    def wait_for_save(self, metadata):
        if self._capacity_only or not self.can_put:
            return

        current_event = None
        if self._save_device is not None:
            for request in metadata.requests:
                if request.can_save:
                    with stock.torch.cuda.device(self._save_device):
                        current_event = stock.torch.cuda.Event()
                        current_event.record()
                    break

        for request in metadata.requests:
            if not request.can_save:
                continue
            request.current_event = current_event
            assert self.kv_send_thread is not None
            self.kv_send_thread.add_request(request)

    def unregister_kv_caches(self):
        raise NotImplementedError("sleep/remap is unsupported")

    def restore_kv_caches(self):
        raise NotImplementedError("sleep/remap is unsupported")

    def close(self):
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            if self.store is not None:
                self.store.cancel()
            threads = [
                thread
                for thread in (self.kv_send_thread, *self.kv_recv_threads)
                if thread is not None
            ]
            for thread in threads:
                thread.stop()
            self.recv_request_queue.close()
            deadline = time.monotonic() + 5
            if self.lookup_server is not None:
                self.lookup_server.close(max(0, deadline - time.monotonic()))
            for thread in threads:
                if thread.ident is not None:
                    thread.join(max(0, deadline - time.monotonic()))
            if self.store is not None:
                result = self.store.close(max(0, deadline - time.monotonic()))
                if result != 0:
                    stock.logger.warning(
                        "DummyClient close unacknowledged; session/SHM retained: %s",
                        self.store.reason,
                    )
