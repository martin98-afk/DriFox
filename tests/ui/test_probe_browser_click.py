"""临时诊断：内置浏览器页面点击链路。"""
from pathlib import Path
import pytest
from PyQt5.QtCore import QPoint, Qt
from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
from app.widgets.servo_view import ServoView, servo_host_path
from app.widgets.tab_panel import TabPanel

HTML = """<!doctype html><style>body{margin:0}#b{position:absolute;left:0;top:0;width:200px;height:100px;background:#ccc}</style>
<button id=b>hit</button><script>window.hits=0;document.getElementById('b').addEventListener('click',()=>{window.hits++})</script>"""


def _open_card(ui_app, qtbot):
    registry = UIPluginRegistry.get_instance()
    if "browser" not in registry._floating_cards:
        plugin_path = Path(__file__).resolve().parents[2] / "plugins" / "system-browser"
        assert registry.load_plugin("system-browser", plugin_path)
    sidebar = ui_app["tm"].findChild(TabPanel)
    sidebar._on_ui_plugin_clicked("browser")
    from ui_plugin_system_browser.browser_window import _get_current_card
    card = _get_current_card()
    assert card is not None
    return card


@pytest.mark.ui
@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_click_fresh_card(ui_app, qtbot, tmp_path):
    card = _open_card(ui_app, qtbot)
    view = card._current_view()
    page = tmp_path / "click.html"
    page.write_text(HTML, encoding="utf-8")
    card.handle_browser_command(page.as_uri())
    qtbot.wait(1500)
    proxy = view.focusProxy() or view
    servo = proxy
    print("proxy:", type(servo).__name__, "visible:", servo.isVisible(), "enabled:", servo.isEnabled(),
          "size:", servo.size(), "geom:", servo.geometry(), "focus:", servo.hasFocus())
    print("process state:", servo._process.state(), "retiring:", servo._process.retiring,
          "ready:", servo._ready, "error:", servo._error)
    sent = []
    original = ServoView._send
    def spy(self, command, **fields):
        sent.append((command, fields))
        return original(self, command, **fields)
    ServoView._send = spy
    try:
        qtbot.mouseClick(servo, Qt.LeftButton, pos=QPoint(50, 50))
        qtbot.wait(500)
        results = []
        view.page().runJavaScript("window.hits", results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=5000)
    finally:
        ServoView._send = original
    print("sent:", sent)
    print("hits:", results)
    assert results == [1]


@pytest.mark.ui
@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_click_after_reload(ui_app, qtbot, tmp_path):
    card = _open_card(ui_app, qtbot)
    view = card._current_view()
    page = tmp_path / "click2.html"
    page.write_text(HTML, encoding="utf-8")
    card.handle_browser_command(page.as_uri())
    qtbot.wait(1500)
    registry = UIPluginRegistry.get_instance()
    registry.reload_plugin("system-browser", Path(__file__).resolve().parents[2] / "plugins" / "system-browser")
    qtbot.wait(2000)
    from ui_plugin_system_browser.browser_window import _get_current_card
    card2 = _get_current_card()
    print("card2 is card:", card2 is card)
    view2 = card2._current_view()
    print("view2:", type(view2).__name__, "proxy:", type(view2.focusProxy()).__name__)
    page2 = tmp_path / "click3.html"
    page2.write_text(HTML, encoding="utf-8")
    card2.handle_browser_command(page2.as_uri())
    qtbot.wait(1500)
    servo = view2.focusProxy() or view2
    print("servo visible:", servo.isVisible(), "enabled:", servo.isEnabled(), "state:", servo._process.state(),
          "retiring:", servo._process.retiring, "ready:", servo._ready, "error:", servo._error)
    qtbot.mouseClick(servo, Qt.LeftButton, pos=QPoint(50, 50))
    qtbot.wait(500)
    results = []
    view2.page().runJavaScript("window.hits", results.append)
    qtbot.waitUntil(lambda: bool(results), timeout=5000)
    print("hits:", results)
    assert results == [1]
