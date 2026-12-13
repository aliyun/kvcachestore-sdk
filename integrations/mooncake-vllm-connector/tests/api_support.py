# SPDX-License-Identifier: Apache-2.0
"""Execute selected ORIGINAL 0.34 source definitions with mocked dependencies.

No vLLM/torch installation or vendoring. Tests exercise the real stock class
methods and handlers, not reimplementations. Skip source-backed tests when the
pinned research checkout (or VLLM034_SOURCE override) is unavailable.
"""

import ast
import dataclasses
import enum
import hashlib
import importlib
import logging
import math
import os
import queue
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import cast

import pytest

SOURCE = Path(
    os.environ.get(
        "VLLM034_SOURCE", "/tmp/vllm-034-research.ZiUz8G/vllm-project-vllm-62d4bc3"
    )
)
PREFIX = "vllm.distributed.kv_transfer.kv_connector.v1"
STORE = PREFIX + ".mooncake.store"


class Spec:
    prefix_cacheable = True
    block_size = 4


class Mamba(Spec):
    mamba_cache_mode = "align"


class Cross(Spec):
    pass


class FakeTensor:
    """A contiguous, byte-addressable CPU cache with optional padded stride."""

    def __init__(self, buffer, blocks=2, stride=4, width=None, offset=0):
        import ctypes

        self.buffer = buffer
        self.blocks, self.block_stride = blocks, stride
        self.width = width or stride
        self.offset = offset
        self.device = "cpu"
        self.shape = (blocks, self.width)
        self.address = ctypes.addressof(buffer)
        self.nbytes = blocks * stride

    def untyped_storage(self):
        return SimpleNamespace(
            data_ptr=lambda: self.address, nbytes=lambda: len(self.buffer)
        )

    def data_ptr(self):
        return self.address + self.offset

    def stride(self, index):
        assert index == 0
        return self.block_stride

    def element_size(self):
        return 1

    def numel(self):
        return self.blocks * self.width

    def __getitem__(self, index):
        assert isinstance(index, int)
        return SimpleNamespace(numel=lambda: self.width)


def execute(path, names, module, namespace):
    tree = ast.parse(path.read_text())
    selected = [
        node
        for node in tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in names
    ]
    assert {node.name for node in selected} == set(names)
    future = ast.ImportFrom(
        module="__future__", names=[ast.alias(name="annotations")], level=0
    )
    tree = ast.fix_missing_locations(
        ast.Module(body=[future, *selected], type_ignores=[])
    )
    module.__dict__.update(namespace)
    exec(compile(tree, str(path), "exec"), module.__dict__)
    return module


@pytest.fixture
def stock_api(monkeypatch):
    directory = SOURCE / "vllm/distributed/kv_transfer/kv_connector/v1"
    if not (directory / "mooncake/store/worker.py").exists():
        pytest.skip("pinned vLLM 0.34 source unavailable; set VLLM034_SOURCE")
    np = pytest.importorskip("numpy")
    created = {}

    def module(name):
        if name in created:
            return created[name]
        value = ModuleType(name)
        value.__path__ = []
        created[name] = value
        monkeypatch.setitem(sys.modules, name, value)
        if "." in name:
            parent, attr = name.rsplit(".", 1)
            setattr(module(parent), attr, value)
        return value

    class Access(enum.Flag):
        IN_PROCESS = 1
        REGISTERS = 2

    module("vllm.config.kv_transfer").KVCacheAccess = Access
    interface = module("vllm.v1.kv_cache_interface")
    interface.CrossAttentionSpec, interface.MambaSpec = Cross, Mamba
    common = {
        "ABC": ABC,
        "abstractmethod": abstractmethod,
        "enum": enum,
        "dataclass": dataclasses.dataclass,
        "field": dataclasses.field,
        "dataclasses": dataclasses,
        "threading": threading,
        "queue": queue,
        "time": time,
        "math": math,
        "cast": cast,
        "Sequence": Sequence,
        "logger": logging.getLogger("stock034"),
        "np": np,
        "is_non_overlapping_and_dense": lambda tensor: True,
        "CacheHitSource": SimpleNamespace(EXTERNAL_UNSPECIFIED="external"),
        "KVCacheAccess": Access,
        "BlockHash": bytes,
        "cdiv": lambda a, b: (a + b - 1) // b,
    }
    base = execute(
        directory / "base.py",
        [
            "KVConnectorBase_V1",
            "SupportsHMA",
            "supports_hma",
            "KVConnectorRole",
            "KVConnectorTransferResults",
        ],
        module(PREFIX + ".base"),
        common,
    )
    common.update(
        {
            name: getattr(base, name)
            for name in (
                "KVConnectorBase_V1",
                "SupportsHMA",
                "KVConnectorRole",
                "KVConnectorTransferResults",
            )
        }
    )
    layout = execute(
        directory / "mooncake/store/layout.py",
        ["KeyMetadata", "PoolKey", "StoreLayout", "RankLocalStoreLayout"],
        module(STORE + ".layout"),
        common,
    )
    common.update(
        {
            name: getattr(layout, name)
            for name in (
                "KeyMetadata",
                "PoolKey",
                "StoreLayout",
                "RankLocalStoreLayout",
            )
        }
    )
    data = execute(
        directory / "mooncake/store/data.py",
        ["ChunkedTokenDatabase", "chunk_hashes_for_block_size"],
        module(STORE + ".data"),
        common,
    )
    common["ChunkedTokenDatabase"] = data.ChunkedTokenDatabase
    env = SimpleNamespace(
        VLLM_MOONCAKE_LOAD_RECV_THREADS=1,
        VLLM_MOONCAKE_STORE_SELECTIVE_LEASE=False,
        VLLM_MOONCAKE_STORE_TIER_LOG=False,
        VLLM_IMAGE_TAG="image:034",
        VLLM_BUILD_COMMIT="62d4bc3",
    )

    class Stats:
        def record_operation(self, **kwargs):
            pass

    class Coordinator:
        @staticmethod
        def from_kv_cache_config(config, vllm, block, hash_block):
            return SimpleNamespace(
                kv_cache_groups=config.kv_cache_groups,
                lcm_block_size=block,
                load_mask=lambda hashes, length: [
                    [True] * (length // block) for _ in config.kv_cache_groups
                ],
            )

    common.update(
        {
            "envs": env,
            "MooncakeStoreConnectorStats": Stats,
            "MooncakeStoreCoordinator": Coordinator,
            "MambaSpec": Mamba,
            "UniformTypeKVCacheSpecs": type("Uniform", (), {}),
            "MLAAttentionSpec": type("MLA", (Spec,), {}),
            "SlidingWindowMLASpec": type("SlidingMLA", (Spec,), {}),
            "rdma_utils": SimpleNamespace(
                get_configured_preferred_segment=lambda extra: None
            ),
            "get_tensor_model_parallel_rank": lambda: 0,
            "get_tensor_model_parallel_world_size": lambda: 1,
            "get_pcp_group": lambda: SimpleNamespace(world_size=1, rank_in_group=0),
            "get_dcp_group": lambda: SimpleNamespace(world_size=1, rank_in_group=0),
            "resolve_kv_cache_block_sizes": lambda config, vllm: (4, 4),
            "group_kernel_blocks": lambda tensor, blocks: tensor,
            "hash_config": lambda config: "config-hash",
            "hash_factors": lambda factors: hashlib.sha256(
                repr(factors).encode()
            ).hexdigest(),
            "MOONCAKE_NO_AVAILABLE_HANDLE": -200,
            "NULL_BLOCK_ID": -1,
        }
    )
    worker_names = [
        "KVTransferThread",
        "KVCacheStoreSendingThread",
        "KVCacheStoreRecvingThread",
        "MooncakeStoreWorker",
        "_resolve_cache_prefix",
        "_replicate_config_supports_group_ids",
        "resolve_store_chunk_size",
        "_rotate_list",
        "_sum_batch_bytes",
        "_make_mooncake_group_id",
    ]
    worker = execute(
        directory / "mooncake/store/worker.py",
        worker_names,
        module(STORE + ".worker"),
        common,
    )

    class Scheduler:
        def __init__(self, config, cache):
            self.config, self.cache = config, cache
            self.client = SimpleNamespace(close=lambda: None)

    module(STORE + ".scheduler").MooncakeStoreScheduler = Scheduler
    common.update(
        MooncakeStoreScheduler=Scheduler, MooncakeStoreWorker=worker.MooncakeStoreWorker
    )
    connector = execute(
        directory / "mooncake/store/connector.py",
        ["MooncakeStoreConnector"],
        module(STORE + ".connector"),
        common,
    )
    protocol = module(STORE + ".protocol")
    protocol.LOOKUP_MSG, protocol.RESP_ERR = b"lookup", b"error"
    protocol.encode_lookup_response = lambda response: b"response"
    module("zmq").REP = 4
    module("mooncake.store").ReplicateConfig = type("ReplicateConfig", (), {})
    # Fail loudly if the adapted constructor accidentally calls either stock ctor.
    monkeypatch.setattr(
        worker.MooncakeStoreWorker,
        "__init__",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("stock worker creates TE")
        ),
    )
    monkeypatch.setattr(
        connector.MooncakeStoreConnector,
        "__init__",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("stock connector ctor")),
    )
    for name in ("threads", "lookup", "worker", "connector"):
        fullname = "mooncake_vllm_connector." + name
        monkeypatch.delitem(sys.modules, fullname, raising=False)
    api = importlib.import_module("mooncake_vllm_connector.connector")
    adapted_worker = importlib.import_module("mooncake_vllm_connector.worker")
    threads = importlib.import_module("mooncake_vllm_connector.threads")
    yield SimpleNamespace(
        connector=api,
        worker=adapted_worker,
        threads=threads,
        stock=worker,
        base=base,
        layout=layout,
        data=data,
        Access=Access,
        monkeypatch=monkeypatch,
        env=env,
    )
    for name in ("threads", "lookup", "worker", "connector"):
        sys.modules.pop("mooncake_vllm_connector." + name, None)


def configs(extra=None, spec=None):
    extra = {
        "real_client_address": "host:50052",
        "cache_prefix": "test",
        **(extra or {}),
    }
    group = SimpleNamespace(
        kv_cache_spec=spec or Spec(), layer_names=["layer"], host_resident=False
    )
    cache = SimpleNamespace(
        kv_cache_groups=[group],
        prefix_cacheable_group_ids=[0],
        num_blocks=2,
        hisparse_host_num_blocks=None,
        has_mamba_layers=False,
        prefix_cache_retention_interval=0,
    )
    vllm = SimpleNamespace(
        kv_transfer_config=SimpleNamespace(
            kv_connector_extra_config=extra, kv_role="kv_both", is_kv_producer=True
        ),
        parallel_config=SimpleNamespace(
            rank=1,
            pipeline_parallel_size=1,
            data_parallel_index=0,
            prefill_context_parallel_size=1,
        ),
        model_config=SimpleNamespace(
            model="org/model",
            enable_sleep_mode=False,
            get_num_layers=lambda p: 1,
            get_total_num_kv_heads=lambda: 1,
            hf_config=SimpleNamespace(_commit_hash="revision"),
        ),
        cache_config=SimpleNamespace(prefix_match_unit=None),
        kv_events_config=None,
    )
    return vllm, cache
