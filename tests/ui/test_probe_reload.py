"""内置浏览器热重载时清理动态页签和迟到的查询结果。"""

from pathlib import Path
import pytest
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from plugins.qt_frontend.widgets.tab_panel import TabPanel

PLUGIN = Path(__file__).resolve().parents[2] / "plugins" / "system-browser"


@pytest.mark.ui
@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_reload_reopens_browser_with_new_module(ui_app, qtbot):
    registry = UIPluginRegistry.get_instance()
    if "browser" not in registry._floating_cards:
        assert registry.load_plugin("system-browser", PLUGIN)
    sidebar = ui_app["tm"].findChild(TabPanel)
    from PyQt5 import sip
    from ui_plugin_system_browser import browser_window as original

    sidebar._on_ui_plugin_clicked("browser")
    card = original._get_current_card()
    assert card is not None
    tabs = set(registry._plugin_tab_owners["system-browser"])
    assert tabs
    assert registry.reload_plugin("system-browser", PLUGIN)
    # 浏览器入口创建动态页签。旧实例随卸载关闭，再点击必须走新注册，且只创建一个页签。
    from ui_plugin_system_browser import browser_window as current

    assert current is not original
    assert not tabs.intersection(registry._plugin_tabs)
    qtbot.waitUntil(lambda: sip.isdeleted(card))
    assert not original.browser_cards()
    sidebar._on_ui_plugin_clicked("browser")
    replacement = current._get_current_card()
    assert replacement is not None and replacement is not card
    try:
        assert len(registry._plugin_tab_owners["system-browser"]) == 1
        qtbot.waitUntil(lambda: replacement._current_view().title() == "新标签页", timeout=15000)
    finally:
        replacement._close_card()
    qtbot.waitUntil(lambda: sip.isdeleted(replacement))


@pytest.mark.ui
@pytest.mark.parametrize("fail", [False, True])
def test_query_finishing_after_qt_shutdown_is_discarded(qapp, fail):
    import threading

    from PyQt5 import sip

    registry = UIPluginRegistry.get_instance()
    if "browser" not in registry._floating_cards:
        assert registry.load_plugin("system-browser", PLUGIN)
    from ui_plugin_system_browser import data

    result = data._QueryResult()
    delivered = []
    result.finished.connect(lambda *args: delivered.append(args))

    def query():
        sip.delete(result)
        if fail:
            raise OSError("read failed")
        return []

    data._ReadQuery(1, query, result, threading.Event()).run()
    assert not delivered
