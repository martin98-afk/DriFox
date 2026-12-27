"""Web 模型行：缺价、零成本和缓存读写。"""

from plugins.qt_frontend.widgets.cards.settings import model_selector_card as selector


def test_cost_display(monkeypatch):
    caps = {}
    monkeypatch.setattr("plugins.conversation_engine.core.modelmeta.model_capabilities.resolve_capabilities_for_model", lambda *args: caps)
    assert selector._model_row("m", "p", True, 0)["prices"] == ["—"] * 3
    caps["cost"] = {"input": 0, "output": 0.41831, "cache_read": 0.003, "cache_write": 0.6}
    row = selector._model_row("m", "p", True, 0)
    assert row["prices"] == ["0", "0.418", "0.003"]
    assert "缓存写：0.6" in row["tip"]
