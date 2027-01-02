"""MCP 编辑卡复用外框时，只让当前表单处理关闭与保存。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent, Qt
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.cards.card_container import CardContainer
from plugins.qt_frontend.widgets.cards.card_manager import GLOBAL_WINDOW_ID, CardManager, ContainerType
from plugins.qt_frontend.widgets.cards.global_card_controller import GlobalCardController


@pytest.fixture
def editor(qtbot, monkeypatch):
    from plugins.extension_host.services import mcp_settings

    monkeypatch.setattr(CardManager, "_instance", None)
    manager = CardManager.get_instance()
    host = QWidget()
    host.close_replace_card = Mock()
    qtbot.addWidget(host)
    container = CardContainer(ContainerType.TOP)
    qtbot.addWidget(container)
    container.bind_card_manager(manager, GLOBAL_WINDOW_ID)
    controller = GlobalCardController(host, container)
    server_list = Mock()
    server_list._get_servers.return_value = [{"name": "wiki"}]
    monkeypatch.setattr(controller, "_settings_popup", SimpleNamespace(mcpListCard=server_list))
    source = Mock()
    source.get_mcp_servers = server_list._get_servers
    monkeypatch.setattr(mcp_settings, "_manager", lambda: source)
    yield controller, source
    manager.unregister_window(GLOBAL_WINDOW_ID)


def test_close_releases_one_use_form(editor):
    controller, _ = editor
    controller._show_mcp_add_card()
    form = controller._mcp_edit_popup
    controller._mcp_edit_card.closed.emit()
    QCoreApplication.sendPostedEvents(form, QEvent.Type.DeferredDelete)
    assert controller._mcp_edit_popup is None and sip.isdeleted(form)
    assert controller._mcp_edit_card.content_layout.count() == 0


def test_replaced_form_cannot_save_the_next_editor(qtbot, editor):
    controller, source = editor
    controller._show_mcp_add_card()
    old = controller._mcp_edit_popup
    controller._show_mcp_edit_card("wiki", {"name": "wiki", "command": "node"})
    current = controller._mcp_edit_popup
    old.saved.emit({"name": "wrong"})
    source.update_mcp_server.assert_not_called()
    source.add_mcp_server.assert_not_called()
    current.saved.emit({"name": "renamed", "command": "node"})
    qtbot.waitUntil(lambda: controller._mcp_edit_popup is None)
    source.update_mcp_server.assert_called_once_with("wiki", {"name": "renamed", "command": "node"})
    assert controller._mcp_edit_popup is None


@pytest.mark.parametrize("editing", [True, False])
def test_failed_storage_keeps_editor_and_allows_retry(qtbot, editor, editing):
    controller, source = editor
    data = {"name": "wiki" if editing else "mail", "command": "node"}
    if editing:
        controller._show_mcp_edit_card("wiki", data)
        save = source.update_mcp_server
        save.return_value = False
    else:
        controller._show_mcp_add_card()
        save = source.add_mcp_server
        save.side_effect = ValueError("private-detail")
    form = controller._mcp_edit_popup
    form.commandEdit.setText("node")
    form.nameEdit.setText(data["name"])
    controller._on_mcp_edit_saved(data)
    qtbot.waitUntil(lambda: form.isEnabled())
    assert controller._mcp_edit_popup is form
    assert form.nameEdit.text() == data["name"] and form.commandEdit.text() == "node"
    assert form._error.text() and "private-detail" not in form._error.text()
    controller._settings_popup.mcpListCard._refresh.assert_not_called()
    save.side_effect = None
    save.return_value = True if editing else None
    form._on_save()
    qtbot.waitUntil(lambda: controller._mcp_edit_popup is None)
    assert save.call_count == 2 and controller._mcp_edit_popup is None


def test_new_server_does_not_overwrite_existing_name(qtbot, editor):
    controller, source = editor
    controller._show_mcp_add_card()
    form = controller._mcp_edit_popup
    form.nameEdit.setText("wiki")
    form.commandEdit.setText("node")
    form._on_save()
    qtbot.waitUntil(lambda: form.isEnabled())
    assert controller._mcp_edit_popup is form and form._error.text()
    source.update_mcp_server.assert_not_called()
    source.add_mcp_server.assert_not_called()


@pytest.mark.parametrize("servers", [[], [{"name": "wiki", "_source": "/other/.mcp.json"}]])
def test_json_draft_survives_removed_or_replaced_source(qtbot, editor, servers):
    controller, source = editor
    controller._show_mcp_edit_card("wiki", {"name": "wiki", "command": "node", "_source": "/user-custom/.mcp.json"})
    controller._settings_popup.mcpListCard._get_servers.return_value = servers
    form = controller._mcp_edit_popup
    draft = '{"name": "renamed", "command": "node"}'
    form.jsonEdit.setPlainText(draft)
    form._on_save()
    qtbot.waitUntil(lambda: form.isEnabled())
    assert controller._mcp_edit_popup is form and form._error.text()
    assert form.jsonEdit.toPlainText() == draft
    source.update_mcp_server.assert_not_called()
    source.add_mcp_server.assert_not_called()


def test_edit_signal_preserves_original_name_and_file_when_payload_omits_name(qtbot, editor):
    controller, source = editor
    original = "/user-custom/.mcp.json"
    controller._settings_popup.mcpListCard._get_servers.return_value = [{"name": "wiki", "_source": original}]
    controller._show_mcp_edit_card("wiki", {"command": "node", "_source": original})
    form = controller._mcp_edit_popup
    form.jsonEdit.setPlainText('{"name": "renamed", "command": "node"}')
    form._on_save()
    qtbot.waitUntil(lambda: controller._mcp_edit_popup is None)
    name, data = source.update_mcp_server.call_args.args
    assert (name, data["name"], data["_source"]) == ("wiki", "renamed", original)
    source.add_mcp_server.assert_not_called()


def test_mode_buttons_follow_current_form_only(editor, qtbot):
    controller, _ = editor
    controller._show_mcp_add_card()
    shell, old = controller._mcp_edit_card, controller._mcp_edit_popup
    buttons = shell._mode_buttons_container
    assert [buttons.itemAt(i).widget().text() for i in range(buttons.count())] == ["表单", "JSON"]
    qtbot.mouseClick(buttons.itemAt(1).widget(), Qt.MouseButton.LeftButton)
    assert old._json_mode

    controller._show_mcp_edit_card("wiki", {"command": "node"})
    current = controller._mcp_edit_popup
    assert current._json_mode
    form_button = buttons.itemAt(0).widget()
    old.modeChanged.emit(False)
    assert buttons.itemAt(0).widget() is form_button
    qtbot.mouseClick(form_button, Qt.MouseButton.LeftButton)
    assert not current._json_mode
    shell.closed.emit()
    controller._refresh_mcp_mode_buttons(True)
    assert buttons.count() == 0

def test_blocked_save_does_not_freeze_or_close_a_replacement_form(editor, qtbot):
    from threading import Event

    controller, source = editor
    entered, release = Event(), Event()

    def save(*args):
        entered.set()
        return release.wait(5)

    source.add_mcp_server.side_effect = save
    controller._show_mcp_add_card()
    original = controller._mcp_edit_popup
    try:
        original.saved.emit({"name": "test", "command": "node"})
        qtbot.waitUntil(entered.is_set)
        assert not original.isEnabled()
        controller._show_mcp_add_card()
        replacement = controller._mcp_edit_popup
        assert replacement.isEnabled() and replacement is not original
    finally:
        release.set()
    from plugins.tool_backend.services.mcp_settings import _writes

    finished = _writes.submit(lambda: None)
    qtbot.waitUntil(finished.done)
    assert controller._mcp_edit_popup is replacement
    source.add_mcp_server.assert_called_once()
