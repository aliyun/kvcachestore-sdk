# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: Copyright contributors to the vLLM project
# Modified constructor/capabilities from vLLM 0.34.0 (62d4bc3).
"""External module_path: mooncake_vllm_connector.connector.

Set kv_connector='MooncakeDummyConnector', load_async=true and an explicit
real_client_address in kv_connector_extra_config. Stock HMA spec validation
is retained (including Mamba align-mode and cross-attention restrictions).
"""

from vllm.config.kv_transfer import KVCacheAccess
from vllm.distributed.kv_transfer.kv_connector.v1.base import (
    KVConnectorBase_V1,
    KVConnectorRole,
)
from vllm.distributed.kv_transfer.kv_connector.v1.mooncake.store.connector import (
    MooncakeStoreConnector,
)
from vllm.distributed.kv_transfer.kv_connector.v1.mooncake.store.scheduler import (
    MooncakeStoreScheduler,
)

from .config import DummyConfig
from .lookup import LookupClient
from .worker import MooncakeDummyWorker


class MooncakeDummyConnector(MooncakeStoreConnector):
    @classmethod
    def kv_cache_access(cls, kv_transfer_config):
        return KVCacheAccess.IN_PROCESS

    @classmethod
    def supports_sleep_mode(cls, kv_transfer_config):
        return False

    @classmethod
    def supports_reset_cache(cls, kv_transfer_config):
        return False

    def __init__(self, vllm_config, role, kv_cache_config=None):
        # Intentionally bypass ONLY the stock connector constructor, not V1Base.
        KVConnectorBase_V1.__init__(self, vllm_config, role, kv_cache_config)
        if kv_cache_config is None:
            raise ValueError("kv_cache_config is required")
        extra = vllm_config.kv_transfer_config.kv_connector_extra_config
        DummyConfig.from_extra(extra)
        if getattr(vllm_config.model_config, "enable_sleep_mode", False):
            raise ValueError("MooncakeDummyConnector does not support sleep mode")
        self.kv_role = vllm_config.kv_transfer_config.kv_role
        self._capacity_only = (
            self.kv_role == "kv_consumer"
            and not extra.get("enable_lookup", True)
            and not extra.get("save_decode_cache", False)
        )
        if not self._capacity_only:
            self._validate_kv_cache_config(vllm_config, kv_cache_config)
        self._kv_cache_events = None
        self.connector_scheduler = None
        self.connector_worker = None
        if role == KVConnectorRole.SCHEDULER:
            self.connector_scheduler = MooncakeStoreScheduler(
                vllm_config, kv_cache_config
            )
            self.connector_scheduler.client = LookupClient(
                self.connector_scheduler.client
            )
        else:
            self.connector_worker = MooncakeDummyWorker(vllm_config, kv_cache_config)

    def reset_cache(self):
        raise NotImplementedError("shared DummyClient store reset is unsupported")

    def unregister_kv_caches(self):
        raise NotImplementedError("sleep/remap is unsupported")

    def restore_kv_caches(self):
        raise NotImplementedError("sleep/remap is unsupported")

    def shutdown(self):
        if getattr(self, "_shutdown_done", False):
            return
        self._shutdown_done = True
        worker = getattr(self, "connector_worker", None)
        if worker is not None:
            worker.close()
        scheduler = getattr(self, "connector_scheduler", None)
        if scheduler is not None:
            scheduler.client.close()
