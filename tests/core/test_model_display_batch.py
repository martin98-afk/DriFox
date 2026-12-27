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
