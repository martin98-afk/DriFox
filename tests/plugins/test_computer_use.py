"""离屏验证电脑控制。驱动仅用替身，禁止连接真实桌面。"""

import importlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QBuffer, QIODevice, Qt
from PyQt5.QtGui import QImage

from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

tool = importlib.import_module("plugins.system-computer-use.tools.computer_use")
ui = importlib.import_module("plugins.system-computer-use.ui")


def context(window, **options):
    config = dict(enabled=True, **options)
    return dict(
        window_id=window,
        session_id="chat",
        turn_local={"turn": "turn"},
        capabilities={"plugin.config.read": lambda: config},
    )


def output(data=None, frame=None, text="ok"):
    return SimpleNamespace(
        is_error=False,
        text=text,
        structured_json=json.dumps(data or {}),
        images=[SimpleNamespace(mime_type="image/png", data_base64=frame)] if frame else [],
    )


@pytest.fixture()
def progress(monkeypatch, qapp):
    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    monkeypatch.setattr(ui, "caps_for", lambda *args, **kwargs: lambda window: dict(session_id="chat", name=window))
    ui.register_ui(registry)
    service = registry.get_service("system-computer-use.progress")
    yield service
    ui.unload_ui(registry)
    qapp.processEvents()


def test_worker_queue_and_cancel(progress, monkeypatch, qapp):
    entered, release, queued, cancelled = Event(), Event(), Event(), Event()
    calls = []

    def fake(ctx, *args):
        calls.append(ctx["window_id"])
        entered.set()
        assert release.wait(4)
        return output()

    monkeypatch.setattr(tool, "_run_in_session", fake)
    progress.updated.connect(lambda key, phase, data: queued.set() if phase == "queued" else None, Qt.DirectConnection)
    a, b = context("A"), context("B")
    b["is_cancelled"] = cancelled.is_set
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(
            tool._impl,
            a,
            action="run_steps",
            steps=[{"tool": "click"}, {"tool": "type_text", "args": {"text": "private"}}],
        )
        try:
            assert entered.wait(2)
            second = pool.submit(tool._impl, b, action="click")
            assert queued.wait(2)
            qapp.processEvents()
            one, two = [progress.notices[c["turn_local"]["progress"]] for c in (a, b)]
            assert one.phase == "running" and two.phase == "queued"
            assert one.title == "A" and two.title == "B"
            assert "点击" in one.detail.text() and "private" not in one.detail.text()
            assert not one.geometry().intersects(two.geometry())
            assert one.windowFlags() & Qt.WindowTransparentForInput
            assert one.testAttribute(Qt.WA_ShowWithoutActivating)
            cancelled.set()
            assert not second.result(2).success
        finally:
            release.set()
        assert first.result(2).success
    qapp.processEvents()
    assert calls == ["A"] and one.phase == "waiting" and len(progress.notices) == 1
    tool._turn_event("abort", {"local": a["turn_local"]})
    qapp.processEvents()
    assert one.badge.text() == "已中止"
    progress.stop()
    assert not progress.notices and not progress.timer.isActive()


def test_driver_session_and_cursor(monkeypatch):
    calls = []

    class Driver:
        async def start_session(self, request):
            calls.append(("start", request.session))

        async def set_agent_cursor_enabled(self, request):
            calls.append(("cursor", request.enabled))
            return output()

        async def set_agent_cursor_badge(self, request):
            raise RuntimeError("unsupported")

        async def call_tool(self, name, args):
            calls.append((name, json.loads(args)["session"]))
            return output()

    monkeypatch.setitem(
        sys.modules,
        "cua_driver",
        SimpleNamespace(
            StartSessionInput=SimpleNamespace,
            CaptureScope=SimpleNamespace(WINDOW="window", DESKTOP="desktop"),
            SetAgentCursorEnabledInput=SimpleNamespace,
            SetAgentCursorBadgeInput=SimpleNamespace,
        ),
    )
    monkeypatch.setattr(tool, "_driver", Driver())
    monkeypatch.setattr(tool, "_sessions", tool.OrderedDict())
    for ctx in (context("A"), context("A"), context("A", show_cursor=False), context("B")):
        assert tool._impl(ctx, action="click").success
    sessions = [s for name, s in calls if name == "click"]
    assert sessions[0] == sessions[1] == sessions[2] != sessions[3]
    assert [flag for name, flag in calls if name == "cursor"] == [True, False, True]
    assert len([s for name, s in calls if name == "start"]) == 2


def test_preview_isolated_and_opt_in(progress, qapp, monkeypatch):
    image = QImage(80, 40, QImage.Format_RGB32)
    image.fill(Qt.blue)
    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    image.save(buffer, "PNG")
    frame = bytes(buffer.data().toBase64()).decode()
    monkeypatch.setattr(tool, "_run_in_session", lambda *a: output({"app_name": "Chrome"}, frame))
    a, b, c = context("A", show_preview=True), context("B"), context("C", show_preview=True, capture_scope="desktop")
    for ctx in (a, b, c):
        result = tool._impl(ctx, action="get_state", pid=3, window_id=4)
        assert result.image_data[0]["data"] == frame
    qapp.processEvents()
    one, two, three = [progress.notices[ctx["turn_local"]["progress"]] for ctx in (a, b, c)]
    assert not one.image.pixmap().isNull() and two.image.pixmap() is None and three.image.pixmap() is None
    assert one.size() == two.size()
    tool._turn_event("finish", {"local": a["turn_local"]})
    qapp.processEvents()
    assert one.image.pixmap() is None and two.phase == "waiting"
    progress.configure("show_progress", False)
    assert not progress.notices
    tool._impl(b, action="get_state", pid=3, window_id=4)
    qapp.processEvents()
    assert not progress.notices


def test_result_compaction(monkeypatch):
    state = {"tree_markdown": "[1] AXButton", "capture_id": "abc", "ui_tree_revision": 44}
    response = output({"observation": {"state": state}, "ok": True, "executed": 1}, text="[1] AXButton")
    monkeypatch.setattr(tool, "_run_in_session", lambda *args: response)
    result = tool._impl(context("A"), action="run_steps", steps=[{"tool": "click"}])
    assert result.content.count("AXButton") == 1 and "abc" in result.content and "ui_tree_revision" in result.content
    raw = tool._impl(context("A"), action="call", tool_name="run_steps", steps=[{"tool": "click"}])
    assert raw.content.count("AXButton") == 2
    response.is_error = True
    assert response.structured_json in tool._impl(context("A"), action="get_state").error
    assert not tool._impl(context("A"), action="get_desktop_state").success
    assert not tool._impl(context("A", max_steps=1), action="run_steps", steps=[{}, {}]).success


def test_settings_only_save_changes(monkeypatch, qapp):
    changes = {}

    def caps(name, **kwargs):
        return changes.get if name.endswith(".read") else changes.__setitem__

    monkeypatch.setattr(ui, "caps_for", caps)
    page = ui._SettingsPage()
    assert not changes
    assert page.feedback["show_progress"].isChecked() and not page.feedback["show_preview"].isChecked()
    page.feedback["show_progress"].setChecked(False)
    assert not page.feedback["show_preview"].isEnabled()
    assert changes == {"show_progress": False}
    page.deleteLater()


def test_loaded_plugin_turn_lifecycle(monkeypatch, qapp):
    from pathlib import Path
    from app.plugins.loaders import plugin_tool_loader
    from app.plugins import session_events
    from app.plugins.capabilities import resolve
    from app.tools.registry import ToolRegistry
    from app.core.tools.tool_executor import ToolExecutor

    root = Path(tool.__file__).parents[1]
    name = root.name
    manifest = json.loads((root / ".drifox-plugin/plugin.json").read_text())
    registry = UIPluginRegistry()
    tools = ToolRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    monkeypatch.setattr(ToolRegistry, "_instance", tools)
    monkeypatch.setattr(resolve, "declared_for", lambda _: manifest["capabilities"])
    monkeypatch.setattr(plugin_tool_loader, "_is_item_enabled", lambda *_: True)
    plugin_tool_loader._register_module(tools, name, tool, root.parent, {})
    assert registry.load_plugin(name, root)
    try:
        progress = registry.get_service(name + ".progress")
        events = session_events.TurnEvents("chat")
        monkeypatch.setattr(tool, "_config", lambda ctx: {"enabled": True})
        monkeypatch.setattr(tool, "_run_in_session", lambda *args: output())
        executor = ToolExecutor.__new__(ToolExecutor)
        executor._session_id = "chat"
        executor._workdir = ""
        executor._builtin_tools = SimpleNamespace(_team_window_id="", _team_agent_name="")
        executor._backend = SimpleNamespace(_window_id="tab")
        ctx = {"_session_events": events, "_cancelled": lambda: False}
        entry = tools.get("computer_use")

        def run(sid):
            return executor._execute_registered_tool(entry, {"action": "list_windows"}, sid, ctx, "call")()

        assert not run("other").success
        # 在实际取得桌面之前，原标签页切到了另一个会话。
        queued = Event()
        progress.updated.connect(
            lambda _, phase, data: queued.set() if phase == "queued" else None, Qt.DirectConnection
        )
        with ThreadPoolExecutor(1) as pool:
            with tool._lock:
                pending = pool.submit(run, "chat")
                assert queued.wait(2)
                executor._session_id = "new"
            assert not pending.result(2).success
        qapp.processEvents()
        assert not progress.notices
        executor._session_id = "chat"
        assert run("chat").success
        qapp.processEvents()
        key = ("tab", "chat", events.turn_id)
        assert progress.notices[key].phase == "waiting"
        events.emit("finish", error="failed")
        qapp.processEvents()
        assert progress.notices[key].badge.text() == "执行出错"
        from PyQt5.QtCore import QEventLoop, QTimer

        loop = QEventLoop()
        QTimer.singleShot(1950, loop.quit)
        loop.exec_()
        assert not progress.notices and not progress.timer.isActive()
    finally:
        registry.unload_plugin(name)
    assert registry.get_service(name + ".progress") is None
    assert not progress.notices
