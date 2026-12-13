import logging

logger = logging.getLogger(__name__)


def register():
    from sglang.srt.mem_cache.storage.backend_factory import StorageBackendFactory

    StorageBackendFactory.register_backend(
        "mooncake",
        "mooncake_sglang_backend.backend",
        "MooncakeKvcsHiCacheBackend",
    )
    logger.info("Registered external Mooncake KVCS prefix-sharing HiCache backend")
