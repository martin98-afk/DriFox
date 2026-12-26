"""侧栏先于历史插件建立，插件没有可见的按钮条目。"""

from importlib import import_module
from unittest.mock import patch

import pytest
from PyQt5.QtWidgets import QWidget

from app.widgets.tab_panel import PANEL_MODE_LIST, PANEL_MODE_TREE, TabPanel


@pytest.fixture
def panel(qtbot, fresh_registry):
    with patch("app.core.sync.config_sync.ConfigSyncService.resume_if_bound"):
        panel = TabPanel()
    qtbot.addWidget(panel)
    panel.set_mode(PANEL_MODE_LIST, persist=False)
    panel.set_collapsed(False)
    panel.refresh_ui_plugins()
    assert panel._history_page is None
    return panel


def _register_history(registry):
    service = import_module("plugins.history-manager.ui").HistoryService()

    def create(parent, context):
        assert context == {"embedded": True}
        page = QWidget(parent)
        service.bind_page(page)
        return page

    service.bind_page_factory(create)
    registry.register_service("history", service, plugin_name="test-history")
    return service


def test_history_service_changes_without_sidebar_button_changes(panel, fresh_registry):
    signature = panel._ui_plugins_signature
    with patch.object(panel, "_rebuild_layout") as rebuild:
        service = _register_history(fresh_registry)
        panel.refresh_ui_plugins()
        page = panel._history_page
        assert page is not None and service.pages() == [page]
        assert panel._history_host.isVisibleTo(panel)
        assert not panel._scroll_area.isVisibleTo(panel)

        panel.refresh_ui_plugins()
        assert panel._history_page is page
        assert service.pages() == [page]

        replacement = _register_history(fresh_registry)
        panel.refresh_ui_plugins()
        assert panel._history_page is not page
        assert replacement.pages() == [panel._history_page]
        assert panel._history_host.layout().count() == 1

        fresh_registry.unload_plugin("test-history")
        panel.refresh_ui_plugins()
        assert panel._history_page is None
        assert not panel._history_host.isVisibleTo(panel)
        assert panel._scroll_area.isVisibleTo(panel)
        assert panel._ui_plugins_signature == signature
        rebuild.assert_not_called()


@pytest.mark.parametrize("other", ["collapsed", "tree", "titlebar"])
def test_history_waits_for_expanded_conversation_list(panel, fresh_registry, other):
    if other == "collapsed":
        panel.set_collapsed(True)
        visible = panel._scroll_area
    elif other == "tree":
        with patch.object(panel, "_warn_tree_mode_in_dev"):
            panel.set_mode(PANEL_MODE_TREE, persist=False)
        visible = panel._tree_scroll
    else:
        fresh_registry.register_titlebar_list("test", "example", "清单", lambda parent: QWidget(parent))
        panel.sync_titlebar_lists(fresh_registry.get_titlebar_lists())
        assert panel.show_titlebar_list("example")
        visible = panel._titlebar_list_host

    service = _register_history(fresh_registry)
    panel.refresh_ui_plugins()
    assert visible.isVisibleTo(panel)
    assert not panel._history_host.isVisibleTo(panel)
    assert not service.pages()

    panel.set_collapsed(False)
    panel.set_mode(PANEL_MODE_LIST, persist=False)
    panel.show_conversation_list()
    assert panel._history_host.isVisibleTo(panel)
    assert service.pages() == [panel._history_page]
