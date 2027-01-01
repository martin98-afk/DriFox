"""侧栏先于历史插件建立，插件没有可见的按钮条目。"""

from importlib import import_module
from unittest.mock import patch

import pytest
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from plugins.qt_frontend.widgets.tab_panel import PANEL_MODE_LIST, PANEL_MODE_TREE, TabItem, TabPanel


@pytest.fixture(autouse=True)
def release_history(fresh_registry):
    yield
    fresh_registry._remove_services()


@pytest.fixture
def panel(qtbot, fresh_registry):
    with patch("plugins.integrations.sync.config_sync.ConfigSyncService.resume_if_bound"):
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
    from drifox_zero.capabilities.registry import CapabilityRegistry

    cid = "service.history-manager:history"
    registry._remove_services("history-manager")
    pool = CapabilityRegistry.get_instance().build_pool(
        surface="ui", plugin="history-manager", host=None, declared={cid}
    )
    registry.publish_service(
        cid, pool, service, methods=("create_page", "pages", "visible_page", "refresh", "sidebar_data", "sidebar_script")
    )
    return service


def test_embedded_history_shares_only_bundled_local_documents(fresh_registry, monkeypatch, tmp_path):
    from pathlib import Path

    from plugins.qt_frontend.widgets import servo_view

    monkeypatch.delenv("DRIFOX_SHARED_PLUGIN_SERVO", raising=False)
    monkeypatch.delenv("DRIFOX_SHARED_SERVO", raising=False)
    monkeypatch.setattr(servo_view, "chat_servo_owner", lambda parent: "chat")
    monkeypatch.setattr(servo_view, "plugin_servo_owner", lambda remote: ("plugin", remote))
    bundled = Path(__file__).resolve().parents[2] / "plugins" / "history-manager"
    monkeypatch.setattr(fresh_registry, "get_plugin_path", lambda name: tmp_path / name)
    assert TabPanel._embedded_history_context(fresh_registry) == {"embedded": True}
    monkeypatch.setattr(fresh_registry, "get_plugin_path", lambda name: bundled)
    owner = TabPanel._embedded_history_context(fresh_registry)["owner_factory"]
    assert owner(False) == "chat"
    assert owner(True) == ("plugin", True)
    for switch in ("DRIFOX_SHARED_PLUGIN_SERVO", "DRIFOX_SHARED_SERVO"):
        monkeypatch.setenv(switch, "0")
        assert TabPanel._embedded_history_context(fresh_registry) == {"embedded": True}
        monkeypatch.delenv(switch)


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

        fresh_registry.unload_plugin("history-manager")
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


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_embedded_history_owns_expanded_sidebar(panel, fresh_registry, qtbot, monkeypatch, request):
    """通过正式插件入口挂载 Web 页，活动条只在收起后才需要原生行。"""
    from tests.plugins.test_history_web_switcher import _reader

    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [
        {"session_id": f"s{i}", "project": "DriFox", "title": title, "pinned": i == 0, "last_time": when}
        for i, (title, when) in enumerate(
            [
                ("会话搜索", "刚刚"),
                ("工作台布局与快捷键", "12 分钟前"),
                ("聊聊本周的进度", "昨天"),
                ("模型参数设置", "周一"),
                ("更新项目日志", "上周"),
            ]
        )
    ]
    apis = {
        "session.history": {"list": lambda *args: records},
        "window.current": lambda: {"session_id": "s0", "project": "DriFox"},
    }
    monkeypatch.setattr(web, "_api", apis.get)
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_relative_time", staticmethod(str))
    from plugins.qt_frontend.capabilities.ui_entry import UIEntry

    import_module("plugins.history-manager.ui").register_ui(UIEntry(fresh_registry, "history-manager"))
    # 真实服务的生命周期挂在能力池，测试结束也要注销。
    request.addfinalizer(lambda: fresh_registry.unload_plugin("history-manager"))
    panel.resize(310, 560)
    panel.refresh_ui_plugins()
    panel.show()
    page = panel._history_page
    assert isinstance(page, web.HistoryPage) and page.isVisible()
    assert not panel._scroll_area.isVisible()
    qtbot.waitUntil(lambda: page._ready, timeout=10000)
    js = _reader(page, qtbot)
    qtbot.waitUntil(lambda: js("document.querySelectorAll('.tree-body .history').length") >= 2)
    index = panel.add_tab("会话搜索", project_initials="D", session_id="s0")
    panel.update_tab_streaming(index, True)
    assert not panel.findChildren(TabItem)
    assert not panel._anim_timer or not panel._anim_timer.isActive()
    panel.set_collapsed(True)
    row = panel._items[index]
    assert isinstance(row, TabItem) and row.isVisible()
    assert row._streaming and row._compact and row._selected and row._project_initials == "D"
    panel.set_collapsed(False)
    assert panel._history_page is page and page.isVisible()
    assert not row.isVisible()
    assert not panel._anim_timer or not panel._anim_timer.isActive()


def test_history_unload_restores_latest_rows_and_animation(panel, fresh_registry):
    """同样数量的活动会话被替换后，卸载服务也要恢复正确的行和计数。"""
    panel.resize(310, 560)
    panel.show()
    with patch("plugins.qt_frontend.widgets.tab_panel.Animations.motion_enabled", return_value=True):
        panel.add_tab("旧会话", session_id="old")
        panel.update_tab_streaming(0, True)
        assert panel._anim_timer.isActive()
        _register_history(fresh_registry)
        panel.refresh_ui_plugins()
        assert not panel._anim_timer.isActive()
        with patch.object(panel, "_rebuild_team_layout", wraps=panel._rebuild_team_layout) as layout:
            panel.remove_tab(0)
            panel.add_tab("会话", session_id="new")
            panel.update_tab_title(0, "新会话")
            panel.update_tab_project(0, "DF", "#123456", "#ffffff")
            panel.update_tab_question(0, True)
            panel.set_tab_team(0, "team")
            panel.update_tab_capsule(0, "leader")
            panel.set_tab_team(0, "")
            assert not isinstance(panel._items[0], TabItem)
            _register_history(fresh_registry)
            panel.refresh_ui_plugins()
            layout.assert_not_called()
            fresh_registry.unload_plugin("history-manager")
            panel.refresh_ui_plugins()
            layout.assert_called_once()
        row = panel._items[0]
        assert isinstance(row, TabItem) and row.isVisible() and not row._compact
        assert row._question and row._selected and not row._role_text and not row._team_mode
        assert row._title == "新会话" and row._project_initials == "DF" and row._project_text_color == "#ffffff"
        assert panel._anim_timer.isActive()
        panel.remove_tab(0)
        assert not panel._anim_timer.isActive()


def test_history_to_native_tree_restores_independent_rows(panel, fresh_registry):
    _register_history(fresh_registry)
    panel.refresh_ui_plugins()
    panel.add_tab("会话", session_id="session")
    panel.update_tab_unread(0, True)
    with patch.object(panel, "_warn_tree_mode_in_dev"):
        panel.set_mode(PANEL_MODE_TREE, persist=False)
    row = panel._items[0]
    assert isinstance(row, TabItem) and row._tree_row and row._unread
    panel.set_mode(PANEL_MODE_LIST, persist=False)
    panel.set_collapsed(True)
    assert panel._items[0] is row and row._compact and not row._tree_row
