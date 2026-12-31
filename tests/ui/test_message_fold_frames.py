"""逐帧验证贴底开合时，正文末行和页脚不会分离。"""

import os

import pytest
from PyQt5.QtCore import QEvent, QObject, QPoint


@pytest.mark.ui
def test_fold_keeps_last_line_at_footer(ui_app, qtbot):
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    mw = ui_app["chat_window"]
    area = mw.chat_scroll_area
    bar = area.verticalScrollBar()
    _reset_to_empty_session(mw)
    previous = mw._append_assistant_message()
    previous.start_streaming_anim()
    previous.append_text("上一条回复。\n\n" * 50)
    previous.finish_streaming()
    qtbot.waitUntil(lambda: previous.is_layout_height_settled() and bar.maximum() > 0)
    card = mw._append_assistant_message()
    card.start_streaming_anim()
    card.append_text("本轮回复。")
    card.finish_streaming()
    qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready))
    viewer = card.viewer
    js = viewer._run_js_sync
    qtbot.waitUntil(lambda: bool(viewer._is_js_ready and js("document.body.textContent.includes('本轮回复')")))
    qtbot.waitUntil(lambda: bar.maximum() > 0 and card.is_layout_height_settled())
    # 用色带代替最后一行文字，检查实际合成像素，单看滚动条和页脚无法发现正文上移。
    js("""
        document.querySelector('#content-placeholder').innerHTML = '<div class="cm-collapsible" data-expanded="true">' +
            '<button class="cm-collapsible__summary">收起</button>' +
            '<div class="cm-collapsible__body" style="height:auto"><div style="height:360px"></div></div></div>' +
            '<div style="background:#ff00ff;height:10px"></div>';
        reportHeight(true);
    """)

    def tail_gap():
        image = viewer._image
        ratio = image.devicePixelRatioF()
        footer = card._footer_bar.mapTo(card, QPoint()).y()
        origin = viewer.mapTo(card, QPoint()).y() + viewer._image_y
        # 采样点与正文内边距都按逻辑像素定义。2× 下第 20 个物理像素还在空白边距内。
        x = round(20 * ratio)
        for y in range(image.height() - 1, -1, -1):
            if image.pixelColor(x, y).name() == "#ff00ff":
                return footer - origin - round(y / ratio)
        return None

    qtbot.waitUntil(lambda: viewer.height() > 360 and tail_gap() is not None)
    bar.setValue(bar.maximum())
    qtbot.waitUntil(
        lambda: card.height() == card.sizeHint().height() and viewer.height() == js("document.body.offsetHeight") + 2
    )
    opened = viewer.height()
    gap = tail_gap()
    assert gap is not None
    frames = []

    class Watch(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Paint:
                frames.append((tail_gap(), bar.maximum() - bar.value()))
            return False

    watch = Watch()
    viewer.installEventFilter(watch)
    try:
        # 反复跨越旧画布和新画布的交接点，单次开合覆盖不到合成时序差异。
        cycles = max(1, int(os.environ.get("DRIFOX_FOLD_CYCLES", "6")))
        for expand in (False, True) * cycles:
            frames.clear()
            js("document.querySelector('.cm-collapsible__summary').click()")
            qtbot.waitUntil(lambda: bool(js("!foldFrames.size && !groupReportFrame")))
            qtbot.waitUntil(lambda: abs(viewer.height() - opened) <= 2 if expand else viewer.height() < opened - 300)
            qtbot.waitUntil(lambda: viewer._image_y == 0 and tail_gap() is not None)
            assert frames
            errors = [(g, bottom) for g, bottom in frames if g is None or abs(g - gap) > 2 or bottom > 2]
            assert not errors, (gap, expand, errors)
        # 过渡进行到一半就反向，旧方向的高度和画面都不能覆盖新方向。
        frames.clear()
        js("document.querySelector('.cm-collapsible__summary').click()")
        qtbot.waitUntil(lambda: viewer.height() < opened - 30)
        js("document.querySelector('.cm-collapsible__summary').click()")
        qtbot.waitUntil(lambda: bool(js("!foldFrames.size && !groupReportFrame")))
        qtbot.waitUntil(lambda: abs(viewer.height() - opened) <= 2 and viewer._image_y == 0)
        assert frames
        assert all(g is not None and abs(g - gap) <= 2 and bottom <= 2 for g, bottom in frames), frames
    finally:
        viewer.removeEventFilter(watch)
