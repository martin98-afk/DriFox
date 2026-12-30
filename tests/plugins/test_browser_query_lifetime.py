"""不创建真实 WebView，手动交付查询结果来验证乱序、合并和卸载。"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QObject

from tests.plugins.test_ui_package_ownership import ui  # noqa: F401


def test_browser_query_burst_and_retirement(ui, monkeypatch):
    reg, _ = ui
    root = Path(__file__).resolve().parents[2] / "plugins" / "system-browser"
    assert reg.load_plugin("system-browser", root)
    browser = sys.modules["ui_plugin_system_browser.browser_window"]
    assert "ui_plugin_system_browser.design_mode" not in sys.modules
    assert "ui_plugin_system_browser.shell" not in sys.modules
    calls, messages = [], []

    class Panel(QObject):
        _query = browser.BrowserWindowCard._query
        private = False

        def __init__(self):
            super().__init__()
            self._requests = {}
            self._records = {}
            self._loader = SimpleNamespace(load=lambda kind, done, on_error: calls.append((kind, done, on_error)))
            self._shell = SimpleNamespace(send=lambda event, args: messages.append((event, args)))

    panel = Panel()
    for _ in range(1000):
        panel._query("history")
    panel._query("downloads")
    assert [kind for kind, *_ in calls] == ["history", "downloads"]
    calls[1][1]([{"path": "one"}])
    calls[0][2]("迟到的错误")
    assert len(calls) == 3 and calls[2][0] == "history"
    assert messages == [("records", ["downloads", [{"path": "one"}], ""])]
    calls[2][1]([{"title": "当前记录"}])
    assert panel._records["history"] == [{"title": "当前记录"}]
    assert not panel._requests
    panel._query("history")
    calls[-1][2]("故障")
    assert messages[-1] == ("records", ["history", [], "读取失败 · 故障"])
    panel._query("history")
    panel._requests.clear()
    calls[-1][1]([{"title": "卸载后返回的结果"}])
    assert len(messages) == 3
    browser._OPEN_CARDS.append(panel)
    monkeypatch.setattr(browser, "_CURRENT_CARD", panel)
    browser._forget_open_card(panel)
    assert panel not in browser._OPEN_CARDS and browser._CURRENT_CARD is None


def test_browser_query_submission_error_frees_callback(ui, monkeypatch):
    reg, _ = ui
    root = Path(__file__).resolve().parents[2] / "plugins" / "system-browser"
    assert reg.load_plugin("system-browser", root)
    data = sys.modules["ui_plugin_system_browser.data"]
    loader = data.AsyncDataLoader()

    def fail(_job):
        raise RuntimeError("pool unavailable")

    monkeypatch.setattr(data, "QThreadPool", SimpleNamespace(globalInstance=lambda: SimpleNamespace(start=fail)))
    with pytest.raises(RuntimeError, match="pool unavailable"):
        loader.load("history", lambda *_: pytest.fail("不应投递"))
    assert not loader._pending
    loader.cleanup()
