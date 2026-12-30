"""所有实例只在完整离屏桌面中创建。"""

import pytest
from PyQt5 import sip
from PyQt5.QtWidgets import QPlainTextEdit

from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry


@pytest.mark.ui
def test_slots_close_only_owned_instances(ui_app, qtbot):
    win = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not win._initialization_in_progress, timeout=30000)
    reg = UIPluginRegistry.get_instance()
    owner = "test-slot-lifetime"
    root = CapabilityRegistry.get_instance().build_pool(plugin=owner, surface="ui", host=None, declared={"ui.slots"})
    child = root.branch("ui.slots")
    slots = child["ui.slots"]
    try:
        slots("register", slot="window", entry_id="test-slot-window", title="草稿", widget_class=QPlainTextEdit)
        shell = reg.open_window("test-slot-window")
        editor = shell._content
        editor.setPlainText("保留我的草稿")
        slots("register", slot="workbench:page", entry_id="test-slot-page", label="预览", widget_class=QPlainTextEdit)
        page = reg.open_workbench_page("test-slot-page")
        assert page is not None
        slots(
            "register",
            slot="card:floating",
            entry_id="test-slot-card",
            title="笔记",
            container="left",
            widget_class=QPlainTextEdit,
            metadata={"primary_entry": "sidebar"},
        )
        reg.reveal_floating_card("test-slot-card", win)
        card = reg.get_floating_card_widget("test-slot-card", win)
        qtbot.waitUntil(card.isVisible)
        assert slots("unregister", slot="card:floating", entry_id="test-slot-card")
        qtbot.waitUntil(lambda: sip.isdeleted(card))
        assert not reg.get_region_entry("sidebar", "test-slot-card")
        assert not any("test-slot-card" in name for name in reg._ui_commands)
        assert editor.toPlainText() == "保留我的草稿"
        assert not sip.isdeleted(page)
        child.close()
        qtbot.waitUntil(lambda: sip.isdeleted(editor) and sip.isdeleted(page))
        assert not reg.get_window_info("test-slot-window")
        assert not reg.get_workbench_page("test-slot-page")
        assert not any(spec[2] == owner for spec in reg._ui_commands.values())
    finally:
        child.close()
        reg.unload_plugin(owner)
