"""会话静态气泡和窗口背景必须与原控件逐像素相同。"""

from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtGui import QImage, QPainter, QPixmap, QRegion
from PyQt5.QtWidgets import QLabel, QWidget

from plugins.qt_frontend.widgets.history_span import HistorySpan
from plugins.qt_frontend.widgets.session_scene import SceneStore, StaticQuestion
from plugins.qt_frontend.widgets.tab_manager_window import _ChatPanel, _WindowBaseLayer


def test_question_replay_matches_pixels_and_expires(qtbot):
    body = QWidget()
    qtbot.addWidget(body)
    body.resize(400, 180)
    slot = HistorySpan(body)
    slot.setGeometry(0, 0, 395, 60)
    card = QWidget(body)
    card.setGeometry(131, 0, 260, 60)
    label = QLabel("历史提问", card)
    label.move(8, 8)
    body.show()
    message = dict(role="user", content=label.text(), timestamp="12:30")
    item = StaticQuestion(card, message)
    expected = QImage(item.size, QImage.Format_ARGB32_Premultiplied)
    expected.setDevicePixelRatio(item.ratio)
    expected.fill(Qt.transparent)
    card.render(expected, QPoint(), QRegion(card.rect()), QWidget.DrawChildren)
    actual = expected.copy()
    actual.fill(Qt.transparent)
    assert actual != expected
    painter = QPainter(actual)
    item.paint(painter, card.rect())
    painter.end()
    assert actual == expected
    assert item.matches(slot, message)
    assert not item.matches(slot, message.copy())
    store = SceneStore()
    store.put(slot, item)
    assert store.used == item.cost + sum(len(strip.data) for strip in store.users)
    store.drop(id(slot))
    assert not store.used and not store.users
    for key, value in [("timestamp", "12:31"), ("content", "新提问"), ("_image_attachments", ["a"])]:
        before = message.copy()
        message[key] = value
        assert not item.matches(slot, message)
        message.clear()
        message.update(before)
    body.resize(390, 180)
    assert not item.matches(slot, message)


@pytest.mark.parametrize("text", ["", ["附件"], "文" * 513])
def test_question_excludes_complex_messages(text):
    assert not StaticQuestion.eligible(dict(role="user", content=text))


def test_cached_panel_reuses_exact_static_pixels_and_tracks_changes(qtbot):
    window = QWidget()
    qtbot.addWidget(window)
    window.resize(320, 220)
    base = window._window_base_layer = _WindowBaseLayer(window)
    base.setGeometry(window.rect())
    label = window._window_bg_label = QLabel(window)
    label.setGeometry(window.rect())
    label.setScaledContents(True)
    pix = QPixmap(64, 48)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.fillRect(7, 9, 44, 35, Qt.blue)
    painter.end()
    label.setPixmap(pix)
    panel = _ChatPanel(window)
    panel.setGeometry(46, 0, 210, 206)
    window.show()
    before = window.grab().toImage()
    panel._compose()
    if not panel.devicePixelRatioF().is_integer():
        assert panel._backdrop is None
        return
    assert panel.testAttribute(Qt.WA_OpaquePaintEvent)
    assert before == window.grab().toImage()
    panel.move(49, 3)
    assert not panel.testAttribute(Qt.WA_OpaquePaintEvent)
    moved = window.grab().toImage()
    assert before != moved
    panel._compose()
    assert moved == window.grab().toImage()
    window._window_anim_layer = SimpleNamespace()
    panel.invalidate_background()
    panel._compose()
    assert not panel.testAttribute(Qt.WA_OpaquePaintEvent)
    assert panel._backdrop is None


@pytest.mark.parametrize("rate,expected", [(30, 30), (60, 84), (88, 88), (120, 120)])
def test_stream_clock_keeps_native_floor_and_resets(qtbot, monkeypatch, rate, expected):
    from plugins.qt_frontend.widgets import servo_view

    view = servo_view.ServoView()
    qtbot.addWidget(view)
    view._composite_band = view._compact_lines = True
    screen = view.screen()
    monkeypatch.setattr(servo_view, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(view, "screen", lambda: SimpleNamespace(
        refreshRate=lambda: rate, size=screen.size, availableSize=screen.availableSize,
    ))
    sent = []
    monkeypatch.setattr(view, "_send", lambda command, **kw: sent.append((command, kw)))
    try:
        view._stream_rows = True
        view._resize_page()
        assert view._last_screen[1] == expected
        view._stream_rows = False
        view._resize_page()
        assert view._last_screen[1] == rate
    finally:
        view.shutdownRenderer()


def test_raster_history_only_for_known_local_text(monkeypatch):
    from plugins.qt_frontend.widgets.history_scene import raster_history

    monkeypatch.setattr("sys.platform", "darwin")
    for option in ("DRIFOX_SWGL", "DRIFOX_SERVO_HOST", "DRIFOX_CANVAS_GL_READ"):
        monkeypatch.delenv(option, raising=False)
    card = SimpleNamespace(_source_message={"role": "assistant", "content": "历史文字"})
    assert raster_history(card)
    for field in ("_streaming", "_separate_stream"):
        setattr(card, field, True)
        assert not raster_history(card)
        delattr(card, field)
    for option, value in (("DRIFOX_SWGL", "0"), ("DRIFOX_SERVO_HOST", "/external"), ("DRIFOX_CANVAS_GL_READ", "1")):
        monkeypatch.setenv(option, value)
        assert not raster_history(card)
        monkeypatch.delenv(option)
    for text in ("", "![a](b)", "<canvas>", "代码" * 2048):
        card._source_message["content"] = text
        assert not raster_history(card)
    card._source_message = None
    assert not raster_history(card)


def test_pool_reserves_software_pages_for_text(monkeypatch):
    from plugins.qt_frontend.widgets import webview_pool

    monkeypatch.setattr(webview_pool, "_ENABLED", True)
    pool = webview_pool.WebViewPool()
    monkeypatch.setattr(pool, "_is_usable", lambda viewer: True)
    monkeypatch.setattr(pool, "_ensure_stats_timer", lambda: None)
    raster = SimpleNamespace(_raster_canvas=True)
    native = SimpleNamespace(_raster_canvas=False)
    pool._bucket("chat", False).extend((raster, native))
    assert pool.acquire() is native
    assert not pool.can_reuse_chat(None)
    assert pool.acquire() is None
    assert pool.can_reuse_chat(None, allow_raster=True)
    assert pool.acquire(allow_raster=True) is raster
