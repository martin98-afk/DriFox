"""设置页反复进入和离开，覆盖 Servo 视图、通道以及旧页面的晚到回调。"""

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtGui import QImage, QColor
from PyQt5.QtWebChannel import QWebChannel

from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsPageBridge, SettingsWebPage
from plugins.qt_frontend.widgets.servo_channel import LocalDocumentTransport
from plugins.qt_frontend.widgets.servo_view import ServoView


def _present_ink(view):
    image = QImage(64, 64, QImage.Format_RGBA8888)
    image.fill(QColor("transparent"))
    for x in range(4, 40):
        for y in range(4, 20):
            image.setPixelColor(x, y, QColor("black"))
    view._image = image
    view.framePresented.emit()


@pytest.fixture
def page(qtbot, monkeypatch):
    # 保留真实 Qt 父子关系、信号和文档绑定，控制外部渲染进程的回执时机。
    monkeypatch.setattr(ServoView, "setHtml", lambda self, html: None)
    monkeypatch.setattr(SettingsWebPage, "document", lambda self: "<main>设置</main>")
    widget = SettingsWebPage({}, values_provider=dict, writers={}, defer_load=True)
    qtbot.addWidget(widget)
    widget.resize(600, 320)
    return widget


def test_repeated_settings_suspension_releases_channel_and_bridge(page):
    retired = []
    for _ in range(8):
        page._resume_view()
        retired.extend([page._view, page._channel, page._bridge, page._transport])
        page._suspend_view()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert not page.findChildren(QWebChannel)
    assert not page.findChildren(SettingsPageBridge)
    assert not page.findChildren(LocalDocumentTransport)
    assert all(sip.isdeleted(obj) for obj in retired)


def test_late_settings_callbacks_cannot_complete_a_different_page(page):
    results = []
    page.documentLoaded.connect(results.append)
    page._resume_view()
    view, bridge = page._view, page._bridge
    page._suspend_view()
    page._resume_view()
    assert page._loading
    view.loadFinished.emit(False)
    bridge.reportHeight(931)
    assert results == []
    assert page._loading and page._waiting_for_content and not page._content_height
    page._view.loadFinished.emit(True)
    page._bridge.reportHeight(417)
    _present_ink(page._view)
    assert results == [True]
    assert not page._loading and not page._waiting_for_content and page._content_height == 417


def test_retired_settings_cannot_edit_or_scroll_the_current_document(page):
    changes = []
    page._writers = {"enabled": changes.append}
    page._actions = {"refresh": lambda: changes.append("refresh")}
    page._resume_view()
    previous = page._bridge
    previous.setMenuOpen(True)
    page._suspend_view()
    page._resume_view()
    previous.setValue("enabled", "old")
    previous.invoke("refresh")
    previous.setScrollTop(900)
    previous.setMenuOpen(True)
    assert not page.menu_open
    assert page._inner_scroll_top == 0
    assert not changes
    page._bridge.setValue("enabled", "current")
    page._bridge.invoke("refresh")
    page._bridge.setScrollTop(72)
    assert changes == ["current", "refresh"]
    assert page._inner_scroll_top == 72


def test_foreground_settings_retries_an_unresponsive_load_once(page, qtbot):
    page._FIRST_CONTENT_MS = 60
    page.show()
    first = page._view
    qtbot.waitUntil(lambda: page._view is not first, timeout=1000)
    second = page._view
    assert second is not None
    qtbot.waitUntil(lambda: page._load_stalled, timeout=1000)
    assert not page._placeholder_timer.isActive()
    assert page._view is second and page._waiting_for_content
    page.hide()
    page.show()
    assert page._view is not second
    assert not page._load_stalled
    page._bridge.reportHeight(315)
    _present_ink(page._view)
    assert not page._placeholder_timer.isActive() and not page._waiting_for_content
    qtbot.waitUntil(lambda: page._committed_height == 315)


def test_settings_does_not_restart_hidden_or_loaded_pages(page, qtbot, monkeypatch):
    page._FIRST_CONTENT_MS = 60
    page.prepare_view()
    view = page._view
    assert not page._placeholder_timer.isActive()
    page.show()
    assert page._placeholder_timer.isActive()
    page.hide()
    assert not page._placeholder_timer.isActive()
    page.show()
    calls = []
    monkeypatch.setattr(page, "_request_height", lambda: calls.append("measure"))
    view.loadFinished.emit(True)
    qtbot.waitUntil(lambda: bool(calls), timeout=1000)
    assert page._view is view
    page._bridge.reportHeight(420)
    _present_ink(view)
    assert calls == ["measure"]
    assert not page._placeholder_timer.isActive()
    assert page._content_height == 420


def test_stalled_local_settings_recovers_in_servo(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    received = []
    original = ServoView.setHtml

    def drop_first_document(view, html):
        received.append(view)
        if len(received) > 1:
            original(view, html)

    monkeypatch.setattr(ServoView, "setHtml", drop_first_document)
    models = {"type": "models", "key": "models", "items": [{"name": "local", "enabled": True}]}
    widget = SettingsWebPage({"sections": [{"rows": [models]}]}, values_provider=dict, writers={})
    qtbot.addWidget(widget)
    widget.resize(660, 460)
    widget.show()
    qtbot.waitUntil(lambda: len(received) == 2, timeout=3000)
    # 新副本在系统负载较高时可能还在启动。到期必须显示提示，并保持同一视图等待宿主。
    qtbot.waitUntil(
        lambda: not widget._waiting_for_renderer or widget._load_stalled, timeout=widget._RENDERER_START_MS + 1000
    )
    if widget._waiting_for_renderer:
        assert widget._load_stalled and widget._view is received[-1]
        assert not widget._placeholder_timer.isActive()
        qtbot.waitUntil(lambda: not widget._waiting_for_renderer, timeout=10000)
    qtbot.waitUntil(lambda: widget._content_height > 0 and not widget._waiting_for_content, timeout=5000)
    assert len(received) == 2 and received[-1] is widget._view
    assert widget.height() == widget._committed_height
    widget.hide()
    widget._suspend_view()


def test_settings_retry_preserves_previous_scroll_until_the_new_document_is_ready(page, qtbot, monkeypatch):
    restored = []
    monkeypatch.setattr(page, "_run_js", restored.append)
    page._FIRST_CONTENT_MS = 60
    page._saved_inner_scroll = 348
    page.show()
    first = page._view
    qtbot.waitUntil(lambda: page._view is not first, timeout=1000)
    assert page._saved_inner_scroll == 348
    page._view.loadFinished.emit(True)
    assert any("__restoreScroll(348)" in callback for callback in restored)
    assert page._saved_inner_scroll == 0


def test_cold_renderer_gets_its_own_deadline_before_the_document(page, qtbot, monkeypatch):
    def accept_local_document(view, html):
        view._url = "file:///settings.html"

    monkeypatch.setattr(ServoView, "setHtml", accept_local_document)
    page._FIRST_CONTENT_MS = 60
    page.show()
    first = page._view
    # 宿主收到建页请求，还没有开始载入。此时重建会浪费冷启动进度。
    assert page._placeholder_timer.interval() == 10000
    qtbot.wait(130)
    assert page._view is first and page._waiting_for_renderer
    assert not page._load_retried and not page._load_stalled
    # 系统首次启动可能很慢。到期提示用户，但保留正在启动的进程和这次建页请求。
    page._placeholder_timer.stop()
    page._on_placeholder_timeout()
    assert page._view is first and page._load_stalled and not page._load_retried
    # 短暂切换页面不能中止最后一个视图正在等待的宿主。
    page.hide()
    assert page._suspend_timer.isActive()
    page.show()
    assert page._view is first and page._waiting_for_renderer
    assert not page._suspend_timer.isActive()
    first.loadStarted.emit()
    assert not page._waiting_for_renderer and not page._load_stalled
    assert page._placeholder_timer.isActive() and page._placeholder_timer.interval() == 60
    # 在 Qt 执行 deleteLater 之前同步交付旧信号。
    page._placeholder_timer.stop()
    page._on_placeholder_timeout()
    assert page._view is not first and page._waiting_for_renderer
    first.loadStarted.emit()
    assert page._waiting_for_renderer
    page._view.loadStarted.emit()
    page._view.loadFinished.emit(True)
    page._bridge.reportHeight(315)
    _present_ink(page._view)
    assert not page._waiting_for_renderer and not page._waiting_for_content
    assert not page._placeholder_timer.isActive()


def test_blank_frame_does_not_withdraw_placeholder_or_shrink_it(page, qtbot):
    page.show()
    view = page._view
    transparent = QImage(64, 64, QImage.Format_RGBA8888)
    transparent.fill(QColor("transparent"))
    view._image = transparent
    page._bridge.reportHeight(20)
    view.framePresented.emit()
    assert page._waiting_for_content
    assert page._committed_height >= 320
    page._on_placeholder_timeout()
    assert page._waiting_for_content
    page._bridge.reportHeight(237)
    view.framePresented.emit()
    assert page._waiting_for_content
    _present_ink(view)
    assert not page._waiting_for_content
    qtbot.waitUntil(lambda: page._committed_height == 237)


def test_static_content_frame_before_height_uses_retained_frame(page, qtbot):
    page.show()
    _present_ink(page._view)
    assert page._waiting_for_content
    page._bridge.reportHeight(120)
    page._on_placeholder_timeout()
    assert not page._waiting_for_content
    qtbot.waitUntil(lambda: page._committed_height == 120)
