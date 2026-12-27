"""Servo 卡片按物理纹理和整帧内存预算确定实际高度。"""

import pytest

from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
from plugins.qt_frontend.widgets.message_card import (
    _PHYSICAL_TEXTURE_LIMIT,
    _logical_height_cap,
    _logical_height_cap_for_area,
)


def test_card_can_grow_past_3000_at_normal_dpi():
    assert CodeWebViewer.surface_height_limit(700, 1.0) == 16000
    assert CodeWebViewer.surface_height_limit(700, 1.25) == 10971


def test_dpr_225_shrinks_below_texture_limit():
    """225% 缩放（black 本机）：上限收缩到 7111，物理尺寸不超纹理上限。"""
    cap = _logical_height_cap(2.25)
    assert cap == 7111
    # 核心不变项：上限 × DPR 不得超物理纹理限制
    assert cap * 2.25 <= _PHYSICAL_TEXTURE_LIMIT


def test_extreme_dpr_floors_at_2000():
    """极端高 DPR 保底 2000，保底本身也不超物理上限。"""
    cap = _logical_height_cap(8.0)
    assert cap == 2000
    assert cap * 8.0 <= _PHYSICAL_TEXTURE_LIMIT


def test_abnormal_dpr_treated_as_1():
    """异常 DPR（0/负数/None）按 1.0 处理。"""
    assert _logical_height_cap(0) == 16000
    assert _logical_height_cap(-1.5) == 16000
    assert _logical_height_cap(None) == 16000


def test_area_cap_bites_at_dpr_225():
    """高 DPI 下由实际宽度及整帧面积决定上限。"""
    cap = _logical_height_cap_for_area(700, 2.25, CodeWebViewer.MAX_SURFACE_MPX)
    assert cap == 3386
    # 不变式：逻辑宽×高×dpr² ≤ 面积上限
    assert (700 * cap) * (2.25**2) <= CodeWebViewer.MAX_SURFACE_MPX * 1_000_000
    assert CodeWebViewer.surface_height_limit(700, 2.25) == cap


def test_area_cap_inactive_at_dpr_1():
    """100% 缩放：换算高度远超 MAX_HEIGHT → 面积上限对老机器等于不生效。"""
    assert _logical_height_cap_for_area(700, 1.0, 12.0) == 17142
    assert _logical_height_cap_for_area(700, 1.0, 12.0) > CodeWebViewer.MAX_HEIGHT


def test_area_cap_halves_when_width_doubles():
    assert _logical_height_cap_for_area(1400, 2.25, 12.0) == 1693
    assert _logical_height_cap_for_area(700, 2.25, 12.0) == 3386


def test_area_cap_abnormal_inputs():
    """异常入参不炸、不留 0 高：dpr 按 1.0，宽/面积非法时保底 200。"""
    assert _logical_height_cap_for_area(700, 0, 12.0) == 17142
    assert _logical_height_cap_for_area(700, None, 12.0) == 17142
    assert _logical_height_cap_for_area(0, 2.25, 12.0) == 200
    assert _logical_height_cap_for_area(None, 2.25, 12.0) == 200
    assert _logical_height_cap_for_area(700, 2.25, 0) == 200


def test_full_reply_scrolls_with_chat_and_hits_visible_content(qtbot):
    from types import SimpleNamespace

    import pytest
    from PyQt5.QtCore import QPoint, QPointF, Qt
    from PyQt5.QtGui import QWheelEvent
    from PyQt5.QtWidgets import QApplication, QScrollArea, QVBoxLayout, QWidget

    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要构建 drifox-servo-host")
    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(640, 460)
    area.setWidgetResizable(True)
    container = QWidget()
    layout = QVBoxLayout(container)
    layout.setAlignment(Qt.AlignTop)
    area.setWidget(container)
    card = MessageCard(role="assistant", model_name="test")
    layout.addWidget(card)
    area.show()
    card.ensure_rendered()
    view = card.viewer
    qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
    js = view._run_js_sync
    js("""(() => {
        const content = document.querySelector('#content-placeholder');
        content.innerHTML = ['#eb1818','#18eb18','#1818eb'].map((color, i) =>
            '<div data-row="' + i + '" style="height:16000px;background:' + color + '">' + i + '</div>').join('');
        content.onclick = e => {window.lastRow = e.target.dataset.row};
        reportHeight();
    })()""")
    qtbot.waitUntil(lambda: view.height() >= 48000)
    body, client, scroll = js("[document.body.scrollHeight,document.body.clientHeight,document.body.scrollTop]")
    assert body == client and view.height() == body + 2 and scroll == 0
    # Qt 在子视图更新高度后异步重排外层布局，滚动前等待卡片同步落高。
    qtbot.waitUntil(lambda: card.height() >= view.height())
    point = QPoint(180, 130)

    def pixel():
        image = area.viewport().grab().toImage()
        ratio = image.devicePixelRatioF()
        return image.pixelColor(round(point.x() * ratio), round(point.y() * ratio)).name()

    # 模拟页面一直有待完成的渲染资源；普通画面仍可提交，稳定截图会等待。
    js("document.documentElement.classList.add('reftest-wait')")
    for y, color, row in [(19000, "#18eb18", "1"), (47000, "#1818eb", "2"), (0, "#eb1818", "0")]:
        area.verticalScrollBar().setValue(y)
        qtbot.mouseClick(view, Qt.LeftButton, pos=view.mapFrom(area.viewport(), point))
        qtbot.waitUntil(lambda: pixel() == color)
        qtbot.waitUntil(lambda: js("window.lastRow") == row)
        assert js("[document.body.scrollTop]") == [0]
        assert view._image.height() <= round(2 * area.height() * view.devicePixelRatioF())

    js("""(() => {
        const content = document.querySelector('#content-placeholder');
        content.insertAdjacentHTML('beforeend',
            '<details style="background:#23bc45"><summary style="height:90px">工具详情</summary>' +
            '<div style="height:250px">已展开</div></details>');
        reportHeight();
    })()""")
    qtbot.waitUntil(lambda: view.height() > 48070)
    # Qt 定位整卡阅读位置后，网页焦点滚动不应再叠加根文档偏移。
    js("document.querySelector('summary').focus()")
    assert js("[window.scrollY, document.body.scrollTop]") == [0, 0]
    # 页尾标题获取焦点时，Qt 外层负责阅读位置，网页不能再叠加一层根滚动。
    js("document.querySelector('summary').focus()")
    assert js("[window.scrollY, document.body.scrollTop]") == [0, 0]
    area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())
    qtbot.waitUntil(lambda: view._paint_y > 46000 and view._band_pending is None)
    # summary 在 Qt 整卡中的位置固定，展开会改变可见分段的起点。
    xy = js("""(() => {
        const r = document.querySelector('summary').getBoundingClientRect();
        const top = parseFloat(document.documentElement.style.getPropertyValue('--dfx-page-top')) || 0;
        return [r.x + 8, r.y - top + 18];
    })()""")
    summary_point = QPoint(round(xy[0]), round(xy[1]))
    qtbot.mouseClick(view, Qt.LeftButton, pos=summary_point)
    qtbot.waitUntil(lambda: js("document.querySelector('details').open") is True)
    qtbot.waitUntil(lambda: view.height() > 48320)
    qtbot.mouseClick(view, Qt.LeftButton, pos=summary_point)
    qtbot.waitUntil(lambda: js("[document.querySelector('details').open]") == [False])
    qtbot.waitUntil(lambda: view.height() < 48320)
    js("document.documentElement.classList.remove('reftest-wait')")
    area.verticalScrollBar().setValue(0)

    # 正文已被点击，普通纵向滚轮仍应交给聊天列表。
    original_host = card._parent
    card._parent = SimpleNamespace(chat_scroll_area=area)
    try:
        local = view.mapFrom(area.viewport(), point)
        wheel = QWheelEvent(QPointF(local), QPointF(view.mapToGlobal(local)), QPoint(), QPoint(0, -120),
                            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
        QApplication.sendEvent(view, wheel)
        assert area.verticalScrollBar().value() > 0 and js("[document.body.scrollTop]") == [0]
    finally:
        card._parent = original_host
    js("document.querySelector('#content-placeholder').innerHTML = '<p>完成</p>'; reportHeight()")
    qtbot.waitUntil(lambda: view.height() < 100 and area.verticalScrollBar().maximum() == 0)
    assert card.height() < 250


def test_streaming_card_reflows_during_window_resize(qtbot):
    import pytest
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要构建 drifox-servo-host")
    host = QWidget()
    qtbot.addWidget(host)
    layout = QVBoxLayout(host)
    card = MessageCard(role="assistant", model_name="test")
    layout.addWidget(card)
    layout.addStretch()
    host.resize(760, 500)
    host.show()
    card.start_streaming_anim()
    card.ensure_rendered()
    view = card.viewer
    qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
    card.sync_width(target_width=720)
    card.append_text("这是一段用于检查宽度改变后自动换行的回复。 " * 24)
    qtbot.waitUntil(lambda: view.height() > 90)
    js = view._run_js_sync

    def fits():
        return abs(view.height() - (js("document.body.scrollHeight") + 2)) <= 2

    qtbot.waitUntil(fits)
    original = view.height()
    card.set_resize_preview_mode(True)
    assert view.isVisible()
    for width in (340, 720):
        host.resize(width + 40, 500)
        card.sync_width(target_width=width)
        qtbot.waitUntil(lambda: view.height() > original * 1.5 if width == 340 else abs(view.height() - original) <= 2)
        qtbot.waitUntil(fits)
        assert card.height() >= view.height()
    card.set_resize_preview_mode(False)


@pytest.mark.parametrize("streaming", [False, True], ids=["completed", "stream-paused"])
def test_card_shrinks_on_overflowing_details_toggle(qtbot, streaming):
    from PyQt5.QtWidgets import QVBoxLayout, QWidget

    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要构建 drifox-servo-host")
    host = QWidget()
    qtbot.addWidget(host)
    layout = QVBoxLayout(host)
    card = MessageCard(role="assistant", animate_entry=False)
    layout.addWidget(card)
    layout.addStretch()
    host.resize(750, 600)
    host.show()
    if streaming:
        card.start_streaming_anim()
    card.ensure_rendered()
    view = card.viewer
    qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
    try:
        js = view._run_js_sync
        if streaming:
            card.append_text("第一段正文。\n\n")
            qtbot.waitUntil(
                lambda: js("document.querySelector('#content-placeholder').textContent.includes('第一段正文')")
            )
        js("""window.foldTestContent = document.querySelector('#content-placeholder');
              foldTestContent.innerHTML = '<div style="position:relative;height:80px"><details open style="position:absolute">' +
                  '<summary>详情</summary><div style="height:470px">正文</div></details></div>'; reportHeight();""")
        qtbot.waitUntil(
            lambda: view.height() > 450 and card.height() >= view.height() and card.height() == card.sizeHint().height()
        )
        overhead = card.height() - view.height()
        for opened in (False, True, False):
            js("foldTestContent.querySelector('summary').click()")

            def toggled():
                state = js("""(() => {
                    const node = foldTestContent.querySelector('details');
                    return [node.hasAttribute('open'), node.hasAttribute('data-fold-motion')];
                })()""")
                assert state == [opened, False], (opened, state)

            qtbot.waitUntil(toggled)
            target = js("document.body.scrollHeight") + 2
            assert (target > 450) == opened

            def settled():
                assert abs(view.height() - target) <= 2, (opened, view.height(), target, view._document_height)
                assert abs(card.height() - overhead - target) <= 2, (opened, card.height(), overhead, target)

            qtbot.waitUntil(settled)
    finally:
        card.cleanup()


def test_consecutive_folds_settle_both_bodies(qtbot):
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.servo_view import servo_host_path

    if servo_host_path() is None:
        pytest.skip("需要构建 drifox-servo-host")
    card = MessageCard(role="assistant", animate_entry=False)
    qtbot.addWidget(card)
    card.show()
    card.ensure_rendered()
    view = card.viewer
    qtbot.waitUntil(lambda: view._is_js_ready, timeout=15000)
    try:
        js = view._run_js_sync
        js("""window.foldTestContent = document.querySelector('#content-placeholder');
              foldTestContent.innerHTML = Array(2).fill('<div class="cm-collapsible" data-expanded="true">' +
                  '<button class="cm-collapsible__summary">收起</button><div class="cm-collapsible__body" style="height:auto">' +
                  '<div style="height:260px">正文</div></div></div>').join(''); reportHeight();""")
        qtbot.waitUntil(lambda: view.height() > 520)
        js("foldTestContent.querySelectorAll('button').forEach(b => b.click())")
        qtbot.waitUntil(lambda: view.height() < 120, timeout=1500)
        heights = "Array.from(foldTestContent.querySelectorAll('.cm-collapsible__body'), b => b.offsetHeight)"

        def wait_for_heights(expected):
            qtbot.waitUntil(
                lambda: js(heights) == expected and abs(view.height() - js("document.body.scrollHeight") - 2) <= 2
            )

        wait_for_heights([0, 0])
        js("for (let i = 0; i < 3; i++) foldTestContent.querySelector('button').click()")
        wait_for_heights([260, 0])
        js("foldTestContent.querySelector('button').click()")
        wait_for_heights([0, 0])
    finally:
        card.cleanup()
