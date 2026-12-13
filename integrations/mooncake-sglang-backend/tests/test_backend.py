import logging

import pytest


class ZeroInt(int):
    pass


INVALID_ACKS = [True, False, None, -1, 1, 0.0, "0", ZeroInt(0)]


def test_registers_exact_prefix_before_parent_warmup(backend_class, fake_sglang):
    config = fake_sglang.config()
    pool = object()
    backend = backend_class(config, pool)

    assert isinstance(backend, fake_sglang.parent)
    assert backend.store is config.native
    assert backend.prefix_registered is True
    assert backend.registered_key_prefix == "tenant_model_"
    assert config.native.events == [
        ("parent_init", False, None, pool),
        ("register", ("tenant_model_",), False, None),
        ("parent_warmup", True, "tenant_model_"),
    ]


def test_prefix_is_derived_from_tag_keys(backend_class, fake_sglang, monkeypatch):
    calls = []

    def tag_keys(self, keys):
        calls.append(list(keys))
        return [f"exact:租户/{key}" for key in keys]

    monkeypatch.setattr(fake_sglang.parent, "_tag_keys", tag_keys)
    config = fake_sglang.config(prefix="not-the-wire-prefix")
    backend = backend_class(config)

    assert calls == [[""]]
    assert backend.registered_key_prefix == "exact:租户/"
    assert config.native.events[1] == ("register", ("exact:租户/",), False, None)


@pytest.mark.parametrize(
    ("prefix", "expected"),
    [("abcd", "abcd_"), ("éé", "éé_"), ("猫a", "猫a_"), ("猫猫", "猫猫_")],
)
def test_prefix_budget_counts_utf8_bytes(backend_class, fake_sglang, prefix, expected):
    assert len(expected.encode("utf-8")) > 4
    config = fake_sglang.config(prefix=prefix)
    backend = backend_class(config)

    assert backend.prefix_registered is True
    assert backend.registered_key_prefix == expected
    assert config.native.events[1] == ("register", (expected,), False, None)


@pytest.mark.parametrize("prefix", [None, "", "a", "abc", "é", "猫"])
def test_missing_or_short_prefix_warns_and_skips(
    backend_class, fake_sglang, prefix, caplog
):
    config = fake_sglang.config(prefix=prefix)
    with caplog.at_level(logging.WARNING):
        backend = backend_class(config)

    assert backend.prefix_registered is False
    assert backend.registered_key_prefix is None
    assert config.native.events == [
        ("parent_init", False, None, None),
        ("parent_warmup", False, None),
    ]
    assert any(record.levelno >= logging.WARNING for record in caplog.records)


@pytest.mark.parametrize("ack", INVALID_ACKS)
def test_registration_requires_strict_zero_ack(backend_class, fake_sglang, ack):
    config = fake_sglang.config()
    config.native.register_result = ack
    with pytest.raises(RuntimeError):
        backend_class(config)

    assert config.native.events == [
        ("parent_init", False, None, None),
        ("register", ("tenant_model_",), False, None),
        ("close",),
    ]
    assert config.native.backend.prefix_registered is False
    assert config.native.backend.registered_key_prefix is None
    assert config.native.backend.store is None


def test_missing_registration_api_cleans_up(backend_class, fake_sglang, monkeypatch):
    config = fake_sglang.config()
    monkeypatch.delattr(type(config.native), "register_key_prefixes")
    with pytest.raises(RuntimeError):
        backend_class(config)

    assert config.native.events == [("parent_init", False, None, None), ("close",)]
    assert config.native.backend.store is None
    assert config.native.backend.prefix_registered is False


def test_registration_exception_cleans_up_and_reraises(backend_class, fake_sglang):
    config = fake_sglang.config()
    error = OSError("registration failed")
    config.native.register_result = error
    with pytest.raises(OSError) as raised:
        backend_class(config)

    assert raised.value is error
    assert config.native.events[-1] == ("close",)
    assert config.native.backend.store is None
    assert config.native.backend.prefix_registered is False
    assert config.native.backend.registered_key_prefix is None


def test_parent_warmup_failure_cleans_up(backend_class, fake_sglang):
    error = LookupError("warmup failed")
    config = fake_sglang.config(warmup_failure=error)
    with pytest.raises(LookupError) as raised:
        backend_class(config)

    assert raised.value is error
    assert config.native.events == [
        ("parent_init", False, None, None),
        ("register", ("tenant_model_",), False, None),
        ("parent_warmup", True, "tenant_model_"),
        ("close",),
    ]
    assert config.native.backend.store is None


@pytest.mark.parametrize("stage", ["failure_before", "failure_after"])
def test_parent_constructor_failure_cleans_up(backend_class, fake_sglang, stage):
    error = LookupError("parent constructor failed")
    config = fake_sglang.config(**{stage: error})
    with pytest.raises(LookupError) as raised:
        backend_class(config)

    assert raised.value is error
    assert config.native.events[-1] == ("close",)
    assert config.native.backend.store is None
    expected = [
        ("parent_init", False, None, None),
        ("register", ("tenant_model_",), False, None),
        ("parent_warmup", True, "tenant_model_"),
    ]
    assert config.native.events[:-1] == (
        expected[:1] if stage == "failure_before" else expected
    )


def test_constructor_failure_before_store_still_calls_close(
    backend_class, fake_sglang, monkeypatch
):
    error = LookupError("before store exists")
    closed = []
    original_close = backend_class.close

    def fail(self, *args, **kwargs):
        assert self.prefix_registered is False
        assert self.registered_key_prefix is None
        raise error

    def close(self):
        closed.append(self)
        return original_close(self)

    monkeypatch.setattr(fake_sglang.parent, "__init__", fail)
    monkeypatch.setattr(backend_class, "close", close)
    with pytest.raises(LookupError) as raised:
        backend_class(fake_sglang.config())

    assert raised.value is error
    assert len(closed) == 1


@pytest.mark.parametrize("close_result", [-1, OSError("close failed")])
def test_cleanup_failure_does_not_mask_constructor_error(
    backend_class, fake_sglang, close_result
):
    error = LookupError("original constructor failure")
    config = fake_sglang.config(failure_before=error)
    config.native.close_result = close_result
    with pytest.raises(LookupError) as raised:
        backend_class(config)

    assert raised.value is error
    assert isinstance(raised.value.__cause__, (RuntimeError, OSError))
    assert config.native.backend.store is config.native
    assert config.native.events[-1] == ("close",)


@pytest.mark.parametrize("prefix", [None, "tenant_model"])
@pytest.mark.parametrize("supported", [False, None, 0, 1, "true"])
def test_standalone_requires_literal_safe_close_support(
    backend_class, fake_sglang, prefix, supported
):
    config = fake_sglang.config(prefix=prefix)
    config.native.safe_close_supported = supported
    with pytest.raises(RuntimeError):
        backend_class(config)

    assert config.native.events == [("parent_init", False, None, None), ("close",)]
    assert config.native.backend.store is None


def test_standalone_requires_safe_close_attribute(
    backend_class, fake_sglang, monkeypatch
):
    config = fake_sglang.config()
    monkeypatch.delattr(type(config.native), "safe_close_supported")
    with pytest.raises(RuntimeError):
        backend_class(config)

    assert config.native.events == [("parent_init", False, None, None), ("close",)]


def test_close_missing_api_retains_store(backend_class, fake_sglang, monkeypatch):
    config = fake_sglang.config()
    backend = backend_class(config)
    monkeypatch.delattr(type(config.native), "close")
    with pytest.raises(AttributeError):
        backend.close()

    assert backend.store is config.native
    assert ("close",) not in config.native.events


def test_non_dummy_registers_without_safe_close_gate(
    backend_class, fake_sglang, monkeypatch
):
    config = fake_sglang.config(standalone_storage=False)
    monkeypatch.delattr(type(config.native), "safe_close_supported")
    backend = backend_class(config)

    assert backend.prefix_registered is True
    assert backend.registered_key_prefix == "tenant_model_"
    assert config.native.events == [
        ("parent_init", False, None, None),
        ("register", ("tenant_model_",), False, None),
        ("parent_warmup", True, "tenant_model_"),
    ]


def test_close_success_and_repeat_are_idempotent(backend_class, fake_sglang):
    config = fake_sglang.config()
    backend = backend_class(config)
    backend.close()
    backend.close()

    assert backend.store is None
    assert config.native.events.count(("close",)) == 1


@pytest.mark.parametrize("has_store", [False, True])
def test_close_without_native_store_is_idempotent(backend_class, has_store):
    backend = object.__new__(backend_class)
    if has_store:
        backend.store = None
    backend.close()
    backend.close()
    assert getattr(backend, "store", None) is None


@pytest.mark.parametrize("ack", INVALID_ACKS)
def test_close_invalid_ack_retains_store_for_retry(backend_class, fake_sglang, ack):
    config = fake_sglang.config()
    backend = backend_class(config)
    config.native.close_result = ack
    with pytest.raises(RuntimeError):
        backend.close()

    assert backend.store is config.native
    config.native.close_result = 0
    backend.close()
    assert backend.store is None
    assert config.native.events.count(("close",)) == 2


def test_close_exception_retains_store_for_retry(backend_class, fake_sglang):
    config = fake_sglang.config()
    backend = backend_class(config)
    error = OSError("native close failed")
    config.native.close_result = error
    with pytest.raises(OSError) as raised:
        backend.close()

    assert raised.value is error
    assert backend.store is config.native
    config.native.close_result = 0
    backend.close()
    assert backend.store is None


@pytest.mark.parametrize("prefix", [None, "tenant_model", "租户"])
def test_tagging_does_not_mutate_keys_or_config(backend_class, fake_sglang, prefix):
    config = fake_sglang.config(prefix=prefix)
    keys = ["hash", "", "tenant_model_hash", "猫", "hash"]
    original = list(keys)
    backend = backend_class(config)

    expected = original if prefix is None else [f"{prefix}_{key}" for key in original]
    assert backend._tag_keys(keys) == expected
    assert backend._tag_keys(keys) == expected
    assert keys == original
    assert backend.config_prefix == prefix
    assert config.prefix == prefix
