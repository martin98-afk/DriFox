"""在同一张已挂载的离屏 Servo 卡片上验证注册、替换与卸载。"""

from weakref import ref

import pytest
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend import window_registry
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tools.eol_guard import write_text_keep_eol as write


@pytest.mark.ui
@pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")
def test_custom_renderer_refreshes_existing_servo_card(qtbot, monkeypatch, tmp_path):
    reg = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", reg)
    window = QWidget()
    window._is_destroyed = False
    monkeypatch.setattr(window_registry, "window_instances", [ref(window)])
    qtbot.addWidget(window)
    window.resize(800, 500)
    layout = QVBoxLayout(window)
    card = MessageCard("assistant", parent=window, animate_entry=False, show_footer=False)
    layout.addWidget(card)
    window.show()
    entry = tmp_path / "ui/__init__.py"
    entry.parent.mkdir()

    def install(label):
        write(
            entry,
            "def register_ui(reg):\n"
            f"    reg['ui.slots']('register', slot='message:content', entry_id='sample', render_func=lambda data, ctx: '<b>{label}</b>')\n",
        )
        assert reg.reload_plugin("test-render", tmp_path)

    try:
        install("first-version")
        card.set_content([{"type": "custom", "custom_type": "sample", "data": {"v": 1}}])
        card.ensure_rendered()
        viewer = card.viewer

        def visible(text):
            return text in str(viewer._run_js_sync("document.body.textContent"))

        qtbot.waitUntil(lambda: visible("first-version"), timeout=8000)
        install("other-version")
        reg.refresh_custom_blocks("test-render")
        qtbot.waitUntil(lambda: visible("other-version"), timeout=8000)
        assert not visible("first-version")
        assert reg.unload_plugin("test-render")
        reg.refresh_custom_blocks("test-render")
        qtbot.waitUntil(lambda: visible("自定义内容块: sample"), timeout=8000)
        assert not visible("other-version") and card.viewer is viewer
    finally:
        reg.unload_plugin("test-render")
        window.close()
