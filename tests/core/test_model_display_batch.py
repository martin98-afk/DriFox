"""选模批量查询与单次查询使用同一优先级，退出批次或切换分区后不复用旧价格。"""

import pytest

from plugins.conversation_engine.core.modelmeta import model_capabilities as caps
from plugins.conversation_engine.core.modelmeta import models_dev_sync


def test_partition_alias_precedence_and_refresh(monkeypatch):
    partition = {"Model": {"price": 1}, "MODEL": {"price": 2}, "Name": {"price": 3}, "name": {"price": 4}}
    partitions = {"gateway": partition}
    catalog = models_dev_sync.DynamicModelsResult({}, {}, partitions)
    monkeypatch.setattr(models_dev_sync, "get_dynamic_models", lambda: catalog)
    monkeypatch.setattr(caps, "_get_models_dev_map", lambda: {"示例": "gateway"})

    def price(name):
        return caps._get_partitioned_model_capabilities(name, "示例")["price"]

    def check_names():
        assert [price(name) for name in ("model", "MODEL", "Name", "NAME")] == [1, 2, 3, 4]

    check_names()
    with pytest.raises(RuntimeError, match="中断构建"), caps.model_display_batch():
        check_names()
        partitions["gateway"] = {"Model": {"price": 5}}
        assert price("model") == 5
        raise RuntimeError("中断构建")
    partitions["gateway"]["Model"] = {"price": 6}
    assert price("model") == 6
    with caps.model_display_batch():
        assert price("model") == 6


def test_provider_def_and_override_reads_expire_after_display(monkeypatch):
    from types import SimpleNamespace

    from plugins.conversation_engine import dependencies
    from plugins.conversation_engine.core.modelmeta.model_declarations import override_key
    from plugins.conversation_engine.registries.provider_registry import ProviderRegistry

    calls = []
    values = {"网关": SimpleNamespace(model_capabilities={"demo": {"context_limit": 4096}})}

    def lookup(name):
        calls.append(name)
        return values.get(name)

    class Config:
        overrides = {}
        reads = 0

        @property
        def value(self):
            self.reads += 1
            return self.overrides

    config = Config()
    monkeypatch.setattr(ProviderRegistry, "get_instance", staticmethod(lambda: SimpleNamespace(get=lookup)))
    monkeypatch.setattr(
        dependencies, "base_configuration", SimpleNamespace(Settings=SimpleNamespace(llm_model_overrides=config))
    )
    monkeypatch.setattr(caps, "get_provider_profile", lambda _: {})
    monkeypatch.setattr(caps, "_lower_chain_caps", lambda *_: {})

    with caps.model_display_batch() as resolve:
        for _ in range(10):
            assert resolve("demo", "网关")["context_limit"] == 4096
            assert resolve("demo", "本地")["context_limit"] != 4096
    assert calls == ["网关", "本地"] and config.reads == 1
    values["本地"] = SimpleNamespace(model_capabilities={"demo": {"context_limit": 2048}})
    config.overrides = {override_key("网关", "demo"): {"声明_上下文长度": 32768}}
    with caps.model_display_batch() as resolve:
        assert resolve("demo", "网关")["context_limit"] == 32768
        assert resolve("demo", "本地")["context_limit"] == 2048
    assert calls == ["网关", "本地"] * 2 and config.reads == 2
    config.overrides = {}
    assert caps.resolve_capabilities_for_model("demo", "网关")["context_limit"] == 4096


def test_catalog_is_consistent_across_partition_and_fallback(monkeypatch):
    calls = []

    def read_catalog():
        calls.append(1)
        n = len(calls)
        return models_dev_sync.DynamicModelsResult({}, {"flat": {"price": n}}, {"demo": {"local": {"price": n * 2}}})

    monkeypatch.setattr(models_dev_sync, "get_dynamic_models", read_catalog)
    monkeypatch.setattr(caps, "_get_models_dev_map", lambda: {"展示供应商": "demo"})
    for version in (1, 2):
        with caps.model_display_batch():
            assert caps._lower_chain_caps("local", "展示供应商")["price"] == version * 2
            assert caps._lower_chain_caps("flat", "展示供应商")["price"] == version
        assert len(calls) == version
    assert caps._get_dynamic_model_capabilities("flat") == {"price": 3}


def test_model_defaults_do_not_mask_per_model_changes(monkeypatch):
    metadata = {}
    monkeypatch.setattr(caps, "get_model_capabilities", lambda model, provider: metadata.get(model, {}))
    monkeypatch.setattr(caps, "get_provider_profile", lambda cfg: {"context_limit": 12000})
    with caps.model_display_batch() as resolve:
        first = resolve("one", "示例")
        first["context_limit"] = 1
        assert resolve("two", "示例")["context_limit"] == 12000
        metadata["two"] = {"context_limit": 4096, "cost": {"input": 1.5}}
        assert resolve("two", "示例")["context_limit"] == 4096
        assert resolve("two", "示例")["cost"]["input"] == 1.5
        sources = {}
        assert resolve("three", "示例", sources)["context_limit"] == 12000
        assert sources["context_limit"] == "family"
        assert (
            caps.resolve_model_capabilities({"模型名称": "three", "声明_上下文长度": 32768}, "示例")["context_limit"]
            == 32768
        )
