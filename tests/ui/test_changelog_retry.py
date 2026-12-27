"""欢迎页更新日志加载失败后可直接重试。仅替换网络响应。"""

import sys
from pathlib import Path

import pytest
from PyQt5.QtCore import QPoint, Qt


@pytest.mark.ui
def test_changelog_retry_preserves_draft(ui_app, qtbot, monkeypatch, ui_capture):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    win = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not win._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    name = "welcome_changelog"
    loaded = registry.is_loaded(name)
    assert registry.ensure_plugin_loaded(name, Path(__file__).resolve().parents[2] / "plugins" / name)
    # 注册插件会异步替换欢迎卡，等刷新后再持有卡片引用。
    qtbot.waitUntil(lambda: not registry._welcome_refresh_pending)
    render = registry.get_welcome_tabs()["changelog"].render_func
    fetcher = sys.modules[render.__module__]._fetcher
    calls = []

    def request(url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            return {"ok": True, "status": 403, "text": "API rate limit exceeded for 192.0.2.1"}
        return {"ok": True, "status": 200, "text": '[{"tag_name":"v1.2.3","body":"更新说明示例"}]'}

    caps = fetcher._caps
    monkeypatch.setattr(fetcher, "_caps", lambda cap: request if cap == "net.http" else caps(cap))
    monkeypatch.setattr(fetcher, "_cache", {})
    monkeypatch.setattr(win, "_first_run_enabled", False)
    win._create_new_session()
    win._show_initial_welcome()
    card = win._get_or_create_welcome_card()
    win.input_area.setPlainText("保留这条草稿")

    def read(js):
        result = []
        card.viewer.runJavaScript(js, result.append)
        qtbot.waitUntil(lambda: bool(result))
        return result[0]

    try:
        index = card._welcome_tab_ids.index("changelog")
        qtbot.mouseClick(card._welcome_tab_buttons[index], Qt.LeftButton)
        qtbot.waitUntil(lambda: getattr(card.viewer, "_is_js_ready", False), timeout=15000)
        qtbot.waitUntil(lambda: "重新加载" in (read("document.body.innerText") or ""))
        message = read("document.body.innerText")
        assert "限制" in message and "192.0.2.1" not in message
        qtbot.waitUntil(lambda: win._welcome_footer._outgoing is None)
        ui_capture(ui_app["tm"], "changelog-error")
        x, y = read(
            """(() => {const r = document.querySelector('.cl-retry').getBoundingClientRect();
            return [r.left + r.width / 2, r.top + r.height / 2]})()"""
        )
        surface = card.viewer.focusProxy() or card.viewer
        qtbot.mouseClick(surface, Qt.LeftButton, pos=QPoint(round(x), round(y)))
        qtbot.waitUntil(lambda: "更新说明示例" in (read("document.body.innerText") or ""))
        assert len(calls) == 2 and win.input_area.toPlainText() == "保留这条草稿"
        ui_capture(ui_app["tm"], "changelog-ok")
    finally:
        card.set_welcome_mode("sessions")
        win.input_area.clear()
        if not loaded:
            registry.unload_plugin(name)
