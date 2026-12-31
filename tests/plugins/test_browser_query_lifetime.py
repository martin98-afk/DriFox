"""不创建真实 WebView，手动交付查询结果来验证乱序、合并和卸载。"""

import sys
import threading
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


def test_browser_visits_are_ordered_without_blocking_and_retired_callback_is_dropped(ui, qtbot, monkeypatch):
    reg, _ = ui
    root = Path(__file__).resolve().parents[2] / "plugins" / "system-browser"
    assert reg.load_plugin("system-browser", root)
    data = sys.modules["ui_plugin_system_browser.data"]
    started, release = threading.Event(), threading.Event()
    calls, results = [], []

    def library(operation, url, title):
        assert operation == "record_history"
        calls.append((url, title))
        if title == "first":
            started.set()
            assert release.wait(3)
        return title != "fail"

    monkeypatch.setattr(data, "library", library)
    old, current = data.AsyncDataLoader(), data.AsyncDataLoader()
    done = lambda value: results.append(("done", value))
    failed = lambda error: results.append(("failed", error))
    try:
        old.record_visit("https://example.invalid", "first", done, on_error=failed)
        qtbot.waitUntil(started.is_set, timeout=1000)
        old.record_visit("https://example.invalid", "retired-queued", done, on_error=failed)
        current.record_visit("https://example.invalid", "second", done, on_error=failed)
        current.record_visit("https://example.invalid", "fail", done, on_error=failed)
        current.record_visit("https://example.invalid", "last", done, on_error=failed)
        assert calls == [("https://example.invalid", "first")] and not results
        old.cleanup()  # 已接受的首条写入仍会完成，但不能回调关闭的卡片
        release.set()
        qtbot.waitUntil(lambda: len(results) == 3, timeout=3000)
        assert [title for _, title in calls] == ["first", "retired-queued", "second", "fail", "last"]
        assert results == [("done", True), ("failed", "后端未确认访问记录提交"), ("done", True)]
        assert not current._pending and not old._pending
    finally:
        release.set()
        old.cleanup()
        current.cleanup()


def test_browser_visit_queue_overload_does_not_report_success(ui, qtbot, monkeypatch):
    reg, _ = ui
    root = Path(__file__).resolve().parents[2] / "plugins" / "system-browser"
    assert reg.load_plugin("system-browser", root)
    data = sys.modules["ui_plugin_system_browser.data"]
    started, release = threading.Event(), threading.Event()
    done = []

    def library(*args):
        started.set()
        assert release.wait(3)
        return True

    monkeypatch.setattr(data, "library", library)
    monkeypatch.setattr(data, "_HISTORY_WRITE_LIMIT", 1)
    loader = data.AsyncDataLoader()
    try:
        loader.record_visit("https://example.invalid/1", "one", done.append)
        qtbot.waitUntil(started.is_set, timeout=1000)
        loader.record_visit("https://example.invalid/2", "two", done.append)
        with pytest.raises(RuntimeError, match="队列已满"):
            loader.record_visit("https://example.invalid/3", "three", done.append)
        assert len(loader._pending) == 2 and not done
        release.set()
        qtbot.waitUntil(lambda: len(done) == 2, timeout=2000)
        assert done == [True, True] and not loader._pending
    finally:
        release.set()
        loader.cleanup()


def test_history_clear_is_an_ordered_barrier(ui, qtbot, monkeypatch):
    reg, _ = ui
    root = Path(__file__).resolve().parents[2] / "plugins" / "system-browser"
    assert reg.load_plugin("system-browser", root)
    data = sys.modules["ui_plugin_system_browser.data"]
    started, release = threading.Event(), threading.Event()
    calls, results = [], []

    def library(operation, *args):
        calls.append(operation)
        if operation == "record_history" and not started.is_set():
            started.set()
            assert release.wait(3)
        return 0 if operation == "clear_history" else True

    monkeypatch.setattr(data, "library", library)
    loader = data.AsyncDataLoader()
    try:
        loader.record_visit("https://example.invalid", "before", results.append)
        qtbot.waitUntil(started.is_set, timeout=1000)
        loader.clear_history(results.append)
        loader.record_visit("https://example.invalid", "after", results.append)
        assert calls == ["record_history"] and not results
        release.set()
        qtbot.waitUntil(lambda: len(results) == 3, timeout=2000)
        assert calls == ["record_history", "clear_history", "record_history"]
        assert results == [True, 0, True] and not loader._pending
    finally:
        release.set()
        loader.cleanup()
