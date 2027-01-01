"""离屏完整窗口。用实际的会话作用域和能力池查询桌面。"""

from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.ui


def test_desktop_window_tools(ui_app, qtbot, monkeypatch):
    from drifox_zero.capabilities.bootstrap import ensure_registered
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from plugins.foundation.utils.config import Settings
    from plugins.qt_frontend.dispatch import install_dispatcher

    install_dispatcher()
    ensure_registered("tool")
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    qtbot.wait(150)
    sid = chat.backend.selected_session_id or ""
    host = SimpleNamespace(_window_id=chat.backend.tool_resources.scope_id)
    registry = CapabilityRegistry.get_instance()

    def context(plugin, capability):
        pool = registry.build_pool(host=host, surface="tool", plugin=plugin, declared={capability})
        return {"session_id": sid, "capabilities": pool}

    ctx = context("system-diagnostics", "service.qt_frontend:desktop_inspect")
    edit = context("capability-manager", "service.qt_frontend:desktop_configure")
    read = import_module("plugins.system-diagnostics.tools.desktop")
    write = import_module("plugins.capability-manager.tools.manage")
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(read._ui, ctx)
        qtbot.waitUntil(future.done, timeout=7500)
        result = future.result()
    assert result.success, result.error
    controls = {r["id"]: r for r in result.data["controls"]}
    assert controls["composer"]["rect"][2] > 0
    assert "composer.send" in controls
    assert not read._ui(dict(ctx, session_id=sid + "other")).success
    cfg = Settings.get_instance()
    monkeypatch.setattr(cfg.ai_capability_management, "value", True)
    settings = read._settings(ctx, query="聊天宽度")
    assert settings.success, settings.error
    row = settings.data["items"][0]
    target = "wide" if row["value"] != "wide" else "full"
    try:
        changed = write._configure(edit, key=row["key"], expected=row["value"], value=target)
        assert changed.success, changed.error
        assert cfg.ui_chat_width.value == target
        assert read._settings(ctx, query=row["key"]).data["items"][0]["value"] == target
    finally:
        cfg.set(cfg.ui_chat_width, row["value"], save=True)
