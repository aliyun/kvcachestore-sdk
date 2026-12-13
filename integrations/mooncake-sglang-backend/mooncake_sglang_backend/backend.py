import logging

from sglang.srt.mem_cache.storage.mooncake_store.mooncake_store import MooncakeStore

logger = logging.getLogger(__name__)


class MooncakeKvcsHiCacheBackend(MooncakeStore):
    def __init__(self, storage_config=None, mem_pool=None):
        self.store = None
        self.prefix_registered = False
        self.registered_key_prefix = None
        try:
            super().__init__(storage_config, mem_pool)
        except Exception as error:
            try:
                self.close()
            except Exception as close_error:
                raise error from close_error
            raise

    def warmup(self):
        if self.config.standalone_storage and (
            getattr(self.store, "safe_close_supported", False) is not True
        ):
            raise RuntimeError(
                "Mooncake DummyClient requires a safe-close native wheel"
            )

        prefix = self._tag_keys([""])[0]
        prefix_bytes = len(prefix.encode("utf-8"))
        if prefix_bytes > 4:
            register = getattr(self.store, "register_key_prefixes", None)
            if not callable(register):
                raise RuntimeError("Mooncake native wheel lacks register_key_prefixes")
            result = register([prefix])
            if type(result) is not int or result != 0:
                raise RuntimeError(
                    f"Mooncake key prefix registration failed, error code: {result!r}"
                )
            self.prefix_registered = True
            self.registered_key_prefix = prefix
            logger.info(
                "Mooncake KVCS key prefix registered: %d bytes, "
                "%d key bytes saved per matching new index entry",
                prefix_bytes,
                prefix_bytes - 4,
            )
        else:
            logger.warning(
                "Mooncake key prefix is absent or at most 4 bytes; "
                "KVCS prefix sharing is not enabled"
            )
        super().warmup()

    def close(self):
        store = getattr(self, "store", None)
        if store is None:
            return
        result = store.close()
        if type(result) is not int or result != 0:
            raise RuntimeError(
                f"Mooncake safe close failed; native mappings retained: {result!r}"
            )
        self.store = None
