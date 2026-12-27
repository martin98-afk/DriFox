"""通过实际侧栏和浏览器命令验证重载前后的 Servo 页面点击。"""

from pathlib import Path

import pytest
from PyQt5.QtCore import QPoint, Qt

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.servo_view import ServoView, servo_host_path
from plugins.qt_frontend.widgets.tab_panel import TabPanel

HTML = """<!doctype html><title>click probe</title>
<style>body{margin:0}#b{position:absolute;left:0;top:0;width:200px;height:100px;background:#ccc}</style>
<button id=b>hit</button><script>window.hits=0;document.getElementById('b').addEventListener('click',()=>{window.hits++})</script>"""

PLUGIN = Path(__file__).resolve().parents[2] / "plugins" / "system-browser"
pytestmark = [pytest.mark.ui, pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")]


def _open_card(ui_app, qtbot):
    registry = UIPluginRegistry.get_instance()
    if "browser" not in registry._floating_cards:
        assert registry.load_plugin("system-browser", PLUGIN)
    sidebar = ui_app["tm"].findChild(TabPanel)
    sidebar._on_ui_plugin_clicked("browser")
    from ui_plugin_system_browser.browser_window import _get_current_card

    card = _get_current_card()
    assert card is not None
    qtbot.waitUntil(card.isVisible)
    return card


def _click_new_page(card, qtbot, path):
    from ui_plugin_system_browser.browser_window import _get_current_card

    path.write_bytes(HTML.encode())
    card.handle_browser_command(path.as_uri())
    # 每条 browser 命令打开一个独立页签，原页是隐藏的空白页。
    current = _get_current_card()
    assert current is not None and current is not card
    view = current._current_view()
    servo = view.focusProxy() or view
    assert isinstance(servo, ServoView)
    qtbot.waitUntil(lambda: servo.isVisible() and view.title() == "click probe", timeout=15000)
    ready = []
    view.page().runJavaScript("document.readyState === 'complete' && window.hits === 0", ready.append)
    qtbot.waitUntil(lambda: bool(ready))
    assert ready == [True]
    qtbot.mouseClick(servo, Qt.LeftButton, pos=QPoint(50, 50))
    # 点击与 JS 查询经过不同的异步通道。只发送一次点击，等待对应 DOM 事件交付。
    results = []
    pending = False

    def capture(value):
        nonlocal pending
        pending = False
        results.append(value)

    def delivered():
        nonlocal pending
        if results and results[-1] != 0:
            return True
        if not pending:
            pending = True
            view.page().runJavaScript("window.hits", capture)
        return False

    qtbot.waitUntil(delivered, timeout=5000)
    assert results[-1] == 1
    return current


def test_click_fresh_card(ui_app, qtbot, tmp_path):
    card = _open_card(ui_app, qtbot)
    current = _click_new_page(card, qtbot, tmp_path / "click.html")
    current._close_card()
    card._close_card()


def test_click_after_reload(ui_app, qtbot, tmp_path):
    card = _open_card(ui_app, qtbot)
    prior = _click_new_page(card, qtbot, tmp_path / "before.html")
    registry = UIPluginRegistry.get_instance()
    assert registry.reload_plugin("system-browser", PLUGIN)
    fresh = _open_card(ui_app, qtbot)
    assert type(fresh) is not type(prior)
    current = _click_new_page(fresh, qtbot, tmp_path / "after.html")
    current._close_card()
    fresh._close_card()
