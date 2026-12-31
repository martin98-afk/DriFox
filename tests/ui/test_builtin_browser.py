"""通过工作台侧栏打开内置浏览器，覆盖旧插件 setPage 崩溃的实际入口。"""

from pathlib import Path

import pytest

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.plugin_webview import WebView
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from plugins.qt_frontend.widgets.tab_panel import TabPanel


@pytest.mark.ui
@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_browser_sidebar_and_navigation(ui_app, qtbot, tmp_path):
    registry = UIPluginRegistry.get_instance()
    if "browser" not in registry._floating_cards:
        plugin_path = Path(__file__).resolve().parents[2] / "plugins" / "system-browser"
        assert registry.load_plugin("system-browser", plugin_path)
    sidebar = ui_app["tm"].findChild(TabPanel)
    sidebar._on_ui_plugin_clicked("browser")
    from ui_plugin_system_browser import browser_window
    from ui_plugin_system_browser.browser_window import _get_current_card

    card = _get_current_card()
    assert card is not None
    first = card._current_view()
    assert isinstance(first, WebView)
    qtbot.waitUntil(lambda: first.title() == "新标签页", timeout=30000)
    assert first.url().toString() == "about:blank"
    example = tmp_path / "example.html"
    example.write_bytes(b"<title>Browser integration</title><p>local page</p>")
    card.handle_browser_command(example.as_uri())
    # browser 命令/开始页搜索每次都新开独立工作台页签
    qtbot.waitUntil(lambda: len(browser_window.browser_cards()) == 2)
    second = _get_current_card()
    assert second is not card
    target_view = second._current_view()
    qtbot.waitUntil(lambda: target_view.title() == "Browser integration", timeout=30000)
    # 新建标签页 = 又一个新的工作台页签（独立 BrowserWindowCard）
    second.handle_browser_new("")
    qtbot.waitUntil(lambda: len(browser_window.browser_cards()) == 3)
    third = _get_current_card()
    assert third not in (card, second)
    assert third._current_view() is not first
    assert third._wb_tab_id
    third._close_card()
    qtbot.waitUntil(lambda: len(browser_window.browser_cards()) == 2 and _get_current_card() is second)
    second._close_card()
    qtbot.waitUntil(lambda: len(browser_window.browser_cards()) == 1)
    qtbot.waitUntil(lambda: _get_current_card() is card)
    card._close_card()
    qtbot.waitUntil(lambda: not browser_window.browser_cards())


@pytest.mark.ui
@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_workbench_recent_page_and_nonadjacent_browser_opener(ui_app, qtbot, monkeypatch, tmp_path, ui_capture):
    from PyQt5.QtCore import QPoint, Qt
    from PyQt5.QtTest import QTest

    from plugins.qt_frontend.widgets.servo_view import ServoView

    qtbot.waitUntil(lambda: not ui_app["chat_window"]._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    if "browser" not in registry.get_floating_cards():
        assert registry.load_plugin("system-browser", Path(__file__).resolve().parents[2] / "plugins/system-browser")
    from ui_plugin_system_browser import browser_window, data
    from ui_plugin_system_browser.control_server import _run_js_sync

    from importlib import import_module

    service = import_module("plugins.system-browser.services")
    monkeypatch.setattr(service.library, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(data, "library", service.execute)
    target = "https://example.org/docs?chapter=2#overview"
    data.record_history("https://docs.example.org/", "开发文档")
    data.record_history("https://news.example.org/", "本周更新")
    data.record_history(target, "工作台操作指南")
    opened = []
    original = ServoView.setUrl

    def intercept(view, url):
        if url.scheme() in {"http", "https"}:
            opened.append(url.toString())
        else:
            original(view, url)

    monkeypatch.setattr(ServoView, "setUrl", intercept)
    window = ui_app["tm"]
    panel = window.workbench_panel
    first = browser_window.open_browser_tab()
    assert first
    origin = panel.current_tab_id()
    other = browser_window.open_browser_tab()
    assert other
    try:
        # 弹窗事件延迟到达时焦点可能已经移到另一个网页，仍按发出事件的卡片返回。
        qtbot.waitUntil(other.isVisible)
        first._current_view().openLinkRequested.emit("https://example.org/link")
        child = browser_window._get_current_card()
        assert child not in (first, other)
        qtbot.waitUntil(child.isVisible)
        child._close_card()
        qtbot.waitUntil(lambda: panel.current_tab_id() == origin and first.isVisible())

        start = panel.open_start_tab()
        page = panel._start_tabs[start]
        qtbot.waitUntil(lambda: page._ready and len(page._web_pages) == 3 and not page._push_pending, timeout=15000)
        assert _run_js_sync(page._view, "document.querySelectorAll('.pop-item').length") == 0

        def click_start_page(selector):
            x, y = _run_js_sync(
                page._view,
                """(() => {
                    const row = document.querySelector('%s').getBoundingClientRect();
                    return [row.left + row.width/2, row.top + row.height/2];
                })()"""
                % selector,
            )
            pos = page._view.mapTo(window, QPoint(round(x), round(y)))
            qtbot.waitUntil(lambda: window.childAt(pos) is page._view.focusProxy())
            QTest.mouseClick(window.windowHandle(), Qt.LeftButton, pos=pos)

        ui_capture(panel, "workbench-idle")
        click_start_page("#q")
        qtbot.waitUntil(lambda: _run_js_sync(page._view, "document.querySelectorAll('.recents .pop-item').length") >= 4)
        ui_capture(panel, "workbench-recent")
        click_start_page(".recents .pop-item")
        qtbot.waitUntil(lambda: target in opened)
        recent = browser_window._get_current_card()
        assert recent not in (first, other)
        qtbot.waitUntil(recent.isVisible)
        panel._on_tab_close_requested(panel.current_tab_id())
        qtbot.waitUntil(lambda: panel.current_tab_id() == origin and first.isVisible())
    finally:
        other._close_card()
        first._close_card()


@pytest.mark.ui
def test_failed_card_constructor_releases_widget(qtbot):
    from PyQt5 import sip
    from PyQt5.QtCore import QCoreApplication, QEvent
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.ui_plugin_registry import _create_floating_card

    parent = QWidget()
    qtbot.addWidget(parent)
    attempted = []

    class BrokenCard(QWidget):
        def __init__(self, parent):
            super().__init__(parent)
            attempted.append(self)
            if len(attempted) > 1:
                raise RuntimeError("旧版插件初始化失败")

    retained = _create_floating_card(BrokenCard, parent)
    with pytest.raises(RuntimeError, match="旧版插件初始化失败"):
        _create_floating_card(BrokenCard, parent)
    assert parent.findChildren(BrokenCard) == [retained]
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert sip.isdeleted(attempted[1])


@pytest.mark.ui
def test_reload_removes_legacy_unregistered_browser(ui_app, qtbot):
    from PyQt5 import sip
    from PyQt5.QtWidgets import QWidget

    registry = UIPluginRegistry.get_instance()
    panel = registry._workbench_panel()
    assert panel is not None
    legacy_class = type(
        "BrowserWindowCard",
        (QWidget,),
        {
            "__module__": "ui_plugin_system_browser.browser_window",
            "_apply_tab_limits": lambda self: None,
        },
    )
    orphan = legacy_class(panel)
    other = QWidget(panel)
    registry.reload_plugin("system-browser", Path(__file__).resolve().parents[2] / "plugins" / "system-browser")
    qtbot.waitUntil(lambda: sip.isdeleted(orphan))
    assert other.parent() is panel
    other.deleteLater()


@pytest.mark.ui
@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_video_routing_uses_same_servo_view_as_other_remote_pages(ui_app, qtbot, monkeypatch):
    """视频、普通网页共用远程视图。本地文档切回隔离视图。"""
    from PyQt5.QtCore import QUrl

    from plugins.qt_frontend.widgets.servo_view import ServoView

    registry = UIPluginRegistry.get_instance()
    if "browser" not in registry._floating_cards:
        assert registry.load_plugin(
            "system-browser", Path(__file__).resolve().parents[2] / "plugins" / "system-browser"
        )
    from ui_plugin_system_browser.browser_view import BrowserView

    opened = []
    monkeypatch.setattr(ServoView, "setUrl", lambda self, url: opened.append((self, url.toString())))
    view = BrowserView()
    qtbot.addWidget(view)
    local = view.focusProxy()
    urls = [
        "https://www.bilibili.com/video/BV1Ntxr6xE7Y/",
        "https://m.bilibili.com/bangumi/play/ep1",
        "https://www.bilibili.com/",
        "https://www.youtube.com/watch?v=example",
        "https://www.bilibili.com.example.org/video/id",
    ]
    for url in urls:
        view.setUrl(QUrl(url))
    remote = view.focusProxy()
    assert isinstance(remote, ServoView) and remote is not local
    assert opened == [(remote, url) for url in urls]
    view.setUrl(QUrl("file:///video/index.html"))
    assert view.focusProxy() is not remote
    assert opened[-1] == (view.focusProxy(), "file:///video/index.html")


@pytest.mark.ui
@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_history_panel_delivers_results_and_query_errors(qtbot, monkeypatch, tmp_path):
    from PyQt5 import sip

    registry = UIPluginRegistry.get_instance()
    if "browser" not in registry._floating_cards:
        assert registry.load_plugin(
            "system-browser", Path(__file__).resolve().parents[2] / "plugins" / "system-browser"
        )
    from ui_plugin_system_browser import browser_window, data
    from ui_plugin_system_browser.browser_window import BrowserWindowCard

    monkeypatch.setattr(browser_window, "_CURRENT_CARD", None)

    from importlib import import_module

    service = import_module("plugins.system-browser.services")
    monkeypatch.setattr(service.library, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(data, "library", service.execute)
    card = BrowserWindowCard()
    data.record_history("https://example.org/test-history", "历史面板回归")
    card.show()
    qtbot.waitUntil(lambda: card._shell.ready, timeout=15000)
    card.open_panel("history")
    qtbot.waitUntil(lambda: len(card._records.get("history", [])) == 1)
    assert card._records["history"][0]["title"] == "历史面板回归"
    qtbot.waitUntil(lambda: "历史面板回归" in _panel_text(card))

    def broken_query(**kwargs):
        raise OSError("测试读取失败")

    monkeypatch.setattr(data, "query_history", broken_query)
    card.open_panel("history")
    qtbot.waitUntil(lambda: "读取失败" in _panel_text(card))
    assert card._records["history"] == []
    card.deleteLater()
    qtbot.waitUntil(lambda: sip.isdeleted(card))


@pytest.mark.ui
@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_video_link_keeps_workbench_non_native(ui_app, qtbot, monkeypatch):
    from PyQt5.QtCore import QPoint, Qt
    from PyQt5.QtTest import QTest

    registry = UIPluginRegistry.get_instance()
    if "browser" not in registry._floating_cards:
        assert registry.load_plugin(
            "system-browser", Path(__file__).resolve().parents[2] / "plugins" / "system-browser"
        )
    from ui_plugin_system_browser import browser_window
    from ui_plugin_system_browser.browser_window import _get_current_card
    from plugins.qt_frontend.widgets.servo_view import ServoView

    # 保留实际的标签创建、远程视图挂载和工具栏命中，不向外部视频网站发请求。
    opened = []
    set_url = ServoView.setUrl

    def open_page(self, url):
        if url.scheme() in {"http", "https"}:
            opened.append((self, url.toString()))
            return
        set_url(self, url)

    monkeypatch.setattr(ServoView, "setUrl", open_page)
    panel = registry._workbench_panel()
    assert panel is not None
    if not _get_current_card() or not _get_current_card().isVisible():
        registry.reveal_floating_card("browser")
    card = _get_current_card()
    start = card._current_view()
    start.openLinkRequested.emit("https://www.bilibili.com/video/BV1NskvzwE7n/")
    # 链接新开页 → 新工作台页签里的独立浏览器卡片
    qtbot.waitUntil(lambda: len(browser_window.browser_cards()) == 2)
    active = _get_current_card()
    assert active is not card
    player = active._current_view()._view
    assert isinstance(player, ServoView)
    assert (player, "https://www.bilibili.com/video/BV1NskvzwE7n/") in opened
    assert not player.testAttribute(Qt.WA_NativeWindow)
    assert not panel.testAttribute(Qt.WA_NativeWindow)
    assert not start.testAttribute(Qt.WA_NativeWindow)
    # 经过主窗坐标命中测试，确认视频区域外的工具栏仍能接收点击。
    window = ui_app["tm"]
    assert window.isAncestorOf(active)
    qtbot.waitUntil(lambda: active._shell.ready, timeout=15000)
    from ui_plugin_system_browser.control_server import _run_js_sync

    def menu_position():
        x, y = _run_js_sync(
            active._shell,
            """(() => {
            const r=document.getElementById('menu').getBoundingClientRect();
            return [r.left+r.width/2,r.top+r.height/2];
        })()""",
        )
        return active._shell.mapTo(window, QPoint(round(x), round(y)))

    qtbot.waitUntil(lambda: window.childAt(menu_position()) is active._shell.focusProxy(), timeout=5000)
    QTest.mouseClick(window.windowHandle(), Qt.LeftButton, pos=menu_position())
    qtbot.waitUntil(lambda: active._panel == "menu")
    center = active._stack.geometry().center()
    qtbot.waitUntil(lambda: active.childAt(center) is active._shell.focusProxy())
    QTest.mouseClick(window.windowHandle(), Qt.LeftButton, pos=menu_position())
    qtbot.waitUntil(lambda: not active._panel)
    qtbot.waitUntil(lambda: active.childAt(center) is player)
    active._close_card()
    qtbot.waitUntil(lambda: _get_current_card() is card)
    # 工作台由后续测试复用。主卡也要摘除，否则关掉新页时它会抢回当前页。
    card._close_card()
    qtbot.waitUntil(lambda: not browser_window.browser_cards())


def _panel_text(card):
    from ui_plugin_system_browser.control_server import _run_js_sync

    return _run_js_sync(card._shell, "document.getElementById('panel').innerText") or ""
