"""分栏拖动中用实际绘制的边缘标记验证 Servo 帧交接。"""

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QImage, QPainter
from PyQt5.QtWidgets import QSplitter, QWidget
import pytest

from app.widgets.plugin_webview import WebView
from app.widgets.servo_view import ServoView, servo_host_path


@pytest.fixture
def pane(qtbot):
    splitter = QSplitter()
    qtbot.addWidget(splitter)
    view = ServoView()
    splitter.addWidget(view)
    splitter.addWidget(QWidget())
    splitter.resize(800, 280)
    splitter.setSizes([400, 396])
    splitter.show()
    qtbot.waitExposed(splitter)
    return splitter, view


def _frame(view, color="#ef0088"):
    ratio = view.devicePixelRatioF()
    w, h = round(view.width() * ratio), round(view.height() * ratio)
    image = QImage(w, h, QImage.Format_RGBA8888_Premultiplied)
    image.setDevicePixelRatio(ratio)
    image.fill(QColor("#eef4fa"))
    painter = QPainter(image)
    for x in (12, view.width() - 28):
        for y in (12, view.height() - 28):
            painter.fillRect(x, y, 16, 16, QColor(color))
    painter.end()
    view._present_frame(image.constBits().asstring(image.byteCount()), w, h)


def _assert_edges(view, color="#ef0088"):
    image = view.grab().toImage()
    ratio = image.devicePixelRatioF()
    for x in (12, view.width() - 28):
        for y in (12, view.height() - 28):
            for dx, dy in ((1, 1), (14, 14), (1, 14), (14, 1)):
                assert image.pixelColor(round((x + dx) * ratio), round((y + dy) * ratio)).name() == color


def test_pending_layout_tracks_both_axes_and_hands_off_latest_size(pane, qtbot):
    splitter, view = pane
    _frame(view)
    splitter.moveSplitter(440, 1)
    _assert_edges(view)
    # 第一张新尺寸帧里仍可能是旧排版。还没等到第二张，用户已经反向拖动。
    _frame(view, "#aabbcc")
    _assert_edges(view)
    splitter.moveSplitter(365, 1)
    splitter.resize(800, 314)
    _assert_edges(view)
    qtbot.waitUntil(lambda: view._last_resize[:2] == (round(365 * view.devicePixelRatioF()), round(314 * view.devicePixelRatioF())))
    _frame(view, "#112233")
    _frame(view, "#224466")
    qtbot.waitUntil(lambda: view._resize_preview is None)
    _assert_edges(view, "#224466")


@pytest.mark.parametrize("action", ["pause", "clear", "close"])
def test_discard_preview_before_view_reuse(pane, action):
    splitter, view = pane
    _frame(view)
    splitter.moveSplitter(412, 1)
    assert view._resize_preview is not None
    if action == "pause":
        view.setFramesPaused(True)
    elif action == "clear":
        view.clear()
    else:
        view.shutdownRenderer()
    assert view._resize_preview is None
    assert not view._resize_guard.isActive()


def test_explicit_columns_move_only_registered_rows(pane):
    splitter, view = pane
    view.setResizeColumns(((0, 40, 48),))
    _frame(view)
    old_width = view.width()
    splitter.moveSplitter(450, 1)
    image = view.grab().toImage()
    ratio = image.devicePixelRatioF()
    for x, y in ((view.width() - 20, 20), (old_width - 20, view.height() - 20)):
        assert image.pixelColor(round(x * ratio), round(y * ratio)).name() == "#ef0088"


@pytest.mark.skipif(servo_host_path() is None, reason="需要 drifox-servo-host")
@pytest.mark.parametrize("orientation", [Qt.Horizontal, Qt.Vertical])
def test_plugin_splitter_tracks_before_renderer_reply(qtbot, orientation):
    splitter = QSplitter(orientation)
    qtbot.addWidget(splitter)
    page = WebView()
    splitter.addWidget(page)
    splitter.addWidget(QWidget())
    splitter.resize(800, 800)
    splitter.setSizes([400, 396])
    splitter.show()
    view = page._view
    try:
        page.setHtml(
            "<!doctype html><style>body{margin:0}div{position:fixed;right:12px;bottom:12px;"
            "width:16px;height:16px;background:#ee0088}</style><div></div>"
        )

        def aligned(image):
            offset = round(20 * image.devicePixelRatioF())
            return not image.isNull() and image.pixelColor(image.width() - offset, image.height() - offset).name() == "#ee0088"

        qtbot.waitUntil(lambda: aligned(view._image), timeout=10000)
        # 不泵事件，检查渲染进程尚未回帧时的同步绘制。
        for position in (432, 458, 370):
            splitter.moveSplitter(position, 1)
            assert aligned(view.grab().toImage())

        def settled():
            ratio = view.devicePixelRatioF()
            return (
                view._resize_preview is None
                and view._image.width() == round(view.width() * ratio)
                and view._image.height() == round(view.height() * ratio)
                and aligned(view._image)
            )

        qtbot.waitUntil(settled, timeout=3000)
    finally:
        view.shutdownRenderer()
