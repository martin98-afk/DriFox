"""历史侧栏调整宽度时，标题原尺寸裁切，状态与悬停操作独立贴右。"""

from importlib import import_module

from PyQt5.QtCore import QEvent, QPointF, Qt
from PyQt5.QtGui import QImage, QMouseEvent
from PyQt5.QtWidgets import QSplitter, QWidget
import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_web_switcher import _reader

pytestmark = pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")


def _move_pointer(qapp, view, y):
    button = Qt.MouseButton.NoButton
    event = QMouseEvent(QEvent.Type.MouseMove, QPointF(25, y), button, button, Qt.KeyboardModifier.NoModifier)
    qapp.sendEvent(view, event)


def _make_splitter(qtbot, monkeypatch, *, embedded):
    web = import_module("plugins.history-manager.ui.history_web_page")
    records = [
        {"session_id": str(i), "title": title, "project": "DriFox", "last_time": stamp}
        for i, (title, stamp) in enumerate(
            [("短标题", "1分钟前"), ("拖动时长标题保持原来的字形和间距" * 3, "12-25 16:20")]
        )
    ]
    monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *args: records}}.get)
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_relative_time", staticmethod(str))
    monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(lambda: {"session_id": "1"}))
    splitter = QSplitter()
    qtbot.addWidget(splitter)
    page = web.HistoryPage(context={"embedded": embedded})
    splitter.addWidget(page)
    splitter.addWidget(QWidget())
    splitter.resize(800, 420)
    splitter.setSizes([335, 461])
    splitter.show()
    view = page._servo_view
    qtbot.waitUntil(lambda: len(view._resize_columns) >= 2 and not view._image.isNull(), timeout=10000)
    qtbot.waitUntil(lambda: view._resize_preview is None)
    return splitter, page


def test_splitter_preserves_title_and_time_pixels(qtbot, monkeypatch):
    # 时间已移入预览。用具有不同右栏宽度的两行校验图像拼接。
    web = import_module("plugins.history-manager.ui.history_web_page")
    monkeypatch.setattr(web.HistoryPage, "_runtime_states", staticmethod(lambda *args: {"0": "error"}))
    splitter, page = _make_splitter(qtbot, monkeypatch, embedded=True)
    view = page._servo_view
    rows = view._resize_columns[:2]
    assert rows[0][2] != rows[1][2]
    _assert_resize_pixels(qtbot, splitter, view, rows)


def test_run_state_overlay_tracks_splitter_before_next_web_frame(qtbot, monkeypatch):
    web = import_module("plugins.history-manager.ui.history_web_page")
    monkeypatch.setattr(
        web.HistoryPage, "_runtime_states", staticmethod(lambda *args: {"0": "streaming", "1": "question"})
    )
    splitter, page = _make_splitter(qtbot, monkeypatch, embedded=True)
    overlay = page._run_state_overlay
    qtbot.waitUntil(lambda: len(overlay._items) >= 2)

    def right_strip():
        ratio = overlay.devicePixelRatioF()
        image = QImage(overlay.size() * ratio, QImage.Format_ARGB32_Premultiplied)
        image.setDevicePixelRatio(ratio)
        image.fill(Qt.GlobalColor.transparent)
        overlay.render(image)
        width = round(64 * ratio)
        return image.copy(image.width() - width, 0, width, image.height())

    reference = right_strip()
    bits = reference.constBits()
    assert bits is not None and any(bits.asstring(reference.sizeInBytes()))
    # 同一个事件循环内多次反向拖动，旋转相位不变，右栏像素应完全一致。
    for width in (394, 321, 295, 411, 340):
        splitter.moveSplitter(width, 1)
        assert overlay.width() == width
        assert right_strip() == reference


def test_embedded_search_tracks_right_edge(qtbot, monkeypatch):
    splitter, page = _make_splitter(qtbot, monkeypatch, embedded=True)
    view = page._servo_view
    page.open_search()
    qtbot.waitUntil(lambda: bool(view._resize_columns) and view._resize_columns[0][0] == 0)
    _assert_resize_pixels(qtbot, splitter, view, [view._resize_columns[0]])


@pytest.mark.parametrize("selector", [".label", ".project", ".history"])
def test_splitter_tracks_hover_buttons_and_toolbar(qtbot, qapp, monkeypatch, selector):
    splitter, page = _make_splitter(qtbot, monkeypatch, embedded=False)
    view = page._servo_view
    js = _reader(page, qtbot)
    y = js(
        f"(() => {{const r = document.querySelector('{selector}').getBoundingClientRect(); return r.top + r.height/2;}})()"
    )
    toolbar = view._resize_columns[0]
    assert toolbar[0] == 0 and toolbar[1] < y

    def hovered():
        return next((row for row in view._resize_columns if row[0] <= y < row[1]), None)

    before = hovered()
    _move_pointer(qapp, view, y)
    qtbot.waitUntil(lambda: hovered() is not None and hovered() != before, timeout=3000)
    if selector == ".history":
        width = js("document.querySelector('.history .chat-actions').offsetWidth")
        assert width > 0 and before and abs(hovered()[2] - before[2] - width) <= 1
    _assert_resize_pixels(qtbot, splitter, view, [toolbar, hovered()])


@pytest.mark.parametrize("state", ["", "streaming", "question", "error", "unread"])
def test_history_hover_preserves_caption_and_badge(qtbot, qapp, monkeypatch, state):
    web = import_module("plugins.history-manager.ui.history_web_page")
    if state == "unread":
        monkeypatch.setattr(web.HistoryPage, "_snapshot", staticmethod(dict))
    elif state:
        monkeypatch.setattr(web.HistoryPage, "_runtime_states", staticmethod(lambda *args: {"0": state}))
    splitter, page = _make_splitter(qtbot, monkeypatch, embedded=True)
    view = page._servo_view
    js = _reader(page, qtbot)
    if state == "unread":
        page.emit("state", {"unreadRows": {"0": True}})
        qtbot.waitUntil(lambda: js("!!document.querySelector('.history .unread-dot')"))
    js("window.testRow = document.querySelector('.history'); void 0")
    metrics = """(() => {
        const caption = testRow.querySelector('.caption').getBoundingClientRect();
        const badge = testRow.querySelector('.run-state, .unread-dot');
        return [caption.width, badge ? badge.getBoundingClientRect().left : 0];
    })()"""
    action_width = "testRow.querySelector('.chat-actions').offsetWidth"
    before = js(metrics)
    assert bool(before[1]) == bool(state)
    assert js(action_width) == 0
    y = js("testRow.getBoundingClientRect().top + testRow.offsetHeight / 2")
    _move_pointer(qapp, view, y)
    qtbot.waitUntil(lambda: js(action_width) > 0)
    available, badge_left = js(metrics)
    assert abs(before[0] - available - js(action_width)) <= 1
    assert badge_left == before[1]
    assert js("""(() => {
        const pin = testRow.querySelector('.row-action');
        const rect = pin.getBoundingClientRect();
        return pin.contains(document.elementFromPoint(rect.left + rect.width/2, rect.top + rect.height/2));
    })()""")
    assert js("testRow.querySelector('.archive-action').offsetWidth > 0") == (state not in ("streaming", "question"))
    _move_pointer(qapp, view, y + 32)
    qtbot.waitUntil(lambda: js(action_width) == 0)
    assert js(metrics) == before


def _assert_resize_pixels(qtbot, splitter, view, rows):
    reference = view.grab().toImage()
    ratio = view.devicePixelRatioF()
    # 同一轮事件循环内多次反向拖动，不能依赖下一张网页帧或松手后再对齐。
    frame = reference
    for width in (368, 401, 312, 290, 355):
        splitter.moveSplitter(width, 1)
        frame = view.grab().toImage()
        assert frame.width() == round(width * ratio)
        for top, bottom, inset in rows:
            y, h, right = round(top * ratio), round((bottom - top) * ratio), round(inset * ratio)
            left = min(reference.width(), frame.width()) - right
            if frame.width() > reference.width():
                gap = reference.width() - right
                assert frame.pixelColor(gap + 5, y + h // 2) == reference.pixelColor(gap, y + h // 2)
            assert frame.copy(0, y, left, h) == reference.copy(0, y, left, h)
            assert frame.copy(frame.width() - right, y, right, h) == reference.copy(
                reference.width() - right, y, right, h
            )

    qtbot.waitUntil(lambda: view._resize_preview is None and view._image.width() == frame.width())
