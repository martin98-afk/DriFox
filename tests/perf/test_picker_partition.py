"""大量本地别名落空时，选模卡应按批次查一次服务商分区。"""

from statistics import median
from time import perf_counter

import pytest

from plugins.conversation_engine.core.modelmeta import model_capabilities as caps
from plugins.conversation_engine.core.modelmeta import models_dev_sync
from plugins.qt_frontend.widgets.cards.settings import model_selector_card as picker


@pytest.mark.perf
def test_picker_with_mixed_case_and_private_aliases(qtbot, monkeypatch):
    class Partition(dict):
        reads = 0

        def items(self):
            self.reads += 1
            return super().items()

    partition = Partition({f"Remote-{i}": {"cost": {"input": i}} for i in range(1500)})
    catalog = models_dev_sync.DynamicModelsResult({}, {}, {"gateway": partition})
    monkeypatch.setattr(models_dev_sync, "get_dynamic_models", lambda: catalog)
    monkeypatch.setattr(caps, "_get_models_dev_map", lambda: {"示例": "gateway"})
    monkeypatch.setattr(picker, "_provider_icon_uri", lambda _: "")
    card = picker.ModelSelectorCardContent()
    qtbot.addWidget(card)
    names = [f"private-{i}" for i in range(500)] + [f"remote-{i}" for i in range(500)]
    times = []
    for i in range(9):
        partition.reads = 0
        partition["Remote-499"] = {"cost": {"input": i}}
        start = perf_counter()
        card.set_providers_data([("示例", names, True)], "示例", "remote-499")
        times.append(1000 * (perf_counter() - start))
        rows = card._groups[0]["models"]
        assert rows[-1]["selected"] and rows[-1]["prices"][0] == str(i)
        assert not rows[0]["selected"] and rows[0]["prices"][0] == "—"
    print(f"千模型选模数据准备 中位 {median(times[1:]):.3f} ms  最慢 {max(times[1:]):.3f} ms")
    assert partition.reads == 1
