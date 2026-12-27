"""分栏拖动中用实际绘制的边缘标记验证 Servo 帧交接。"""

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QImage, QPainter
from PyQt5.QtWidgets import QSplitter, QWidget
import pytest

from plugins.qt_frontend.widgets.plugin_webview import WebView
from plugins.qt_frontend.widgets.servo_view import ServoView, servo_host_path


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


def test_resize_preserves_icons_near_preview_edges(pane):
    splitter, view = pane
    _frame(view)
    ratio = view.devicePixelRatioF()
    painter = QPainter(view._image)
    x, y = view.width() - 64, view.height() - 64
    painter.fillRect(x - 10, y - 10, 20, 20, QColor("#0088ee"))
    painter.end()
    before = view.grab().toImage()
    splitter.moveSplitter(view.width() + 50, 1)
    splitter.resize(800, view.height() + 50)
    after = view.grab().toImage()
    region = (round((x - 20) * ratio), round((y - 20) * ratio), round(40 * ratio), round(40 * ratio))
    assert after.copy(*region) == before.copy(*region)
    assert after.pixelColor(round((x + 25) * ratio), round(y * ratio)).name() == "#eef4fa"
    _assert_edges(view)


def test_resize_does_not_extend_dense_image(pane):
    splitter, view = pane
    _frame(view)
    painter = QPainter(view._image)
    for x in range(0, view.width(), 2):
        painter.fillRect(x, 0, 1, view.height(), QColor("#0088ee"))
    painter.end()
    before = view.grab().toImage()
    splitter.moveSplitter(view.width() + 50, 1)
    after = view.grab().toImage()
    assert after.copy(before.rect()) == before
    splitter.moveSplitter(view.width() - 100, 1)
    smaller = view.grab().toImage()
    assert smaller == before.copy(smaller.rect())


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
    ratio = view.devicePixelRatioF()
    qtbot.waitUntil(lambda: view._last_resize[:2] == (round(365 * ratio), round(314 * ratio)))
    # 等待下一帧超时只能推进视口，不能把刚到的旧排版当作新预览。
    _assert_edges(view)
    _frame(view, "#112233")
    _frame(view, "#224466")
    qtbot.waitUntil(lambda: view._resize_preview is None)
    _assert_edges(view, "#224466")


@pytest.mark.parametrize("reason", ["band", "offset", "opt_out"])
def test_partial_or_managed_frames_never_defer_resize(pane, reason):
    splitter, view = pane
    _frame(view)
    if reason == "band":
        view._band_pending = object()
    elif reason == "offset":
        view._image_y = 40
    else:
        view._preview_splitter_resize = False
    for target in (412, 430):
        splitter.moveSplitter(target, 1)
        assert view._last_resize[0] == round(target * view.devicePixelRatioF())
        assert view._resize_preview is None


def test_single_static_frame_eventually_replaces_preview(pane, qtbot):
    splitter, view = pane
    _frame(view)
    splitter.moveSplitter(432, 1)
    _frame(view, "#224466")
    _assert_edges(view)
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


def test_release_submits_latest_size_before_returning_to_the_event_loop(pane, qtbot):
    from plugins.qt_frontend.widgets.splitter_corners import SplitterCornerController

    splitter, view = pane
    controller = SplitterCornerController(splitter)
    controller.dragFinished.connect(ServoView.flush_splitter_resizes)
    handle = splitter.handle(1)
    _frame(view)
    try:
        qtbot.mousePress(handle, Qt.LeftButton)
        splitter.moveSplitter(432, 1)
        splitter.moveSplitter(455, 1)
        qtbot.mouseRelease(handle, Qt.LeftButton)
        assert view._last_resize[0] == round(view.width() * view.devicePixelRatioF())
        _assert_edges(view)
    finally:
        controller.stop()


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
            "width:16px;height:16px;background:#ee0088}"
            "b{position:fixed;left:120px;top:120px;width:40px;height:40px;background:#0088ee}"
            "</style><div></div><b></b>"
        )

        def aligned(image):
            offset = round(20 * image.devicePixelRatioF())
            return (
                not image.isNull()
                and image.pixelColor(image.width() - offset, image.height() - offset).name() == "#ee0088"
            )

        qtbot.waitUntil(lambda: aligned(view._image), timeout=10000)
        def middle():
            image = view.grab().toImage()
            ratio = image.devicePixelRatioF()
            return image.copy(round(100 * ratio), round(100 * ratio), round(90 * ratio), round(90 * ratio))

        reference = middle()
        assert reference.pixelColor(reference.width() // 2, reference.height() // 2).name() == "#0088ee"
        # 不泵事件，检查渲染进程尚未回帧时的同步绘制。
        for position in (432, 458, 370):
            splitter.moveSplitter(position, 1)
            assert aligned(view.grab().toImage())
            assert middle() == reference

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
