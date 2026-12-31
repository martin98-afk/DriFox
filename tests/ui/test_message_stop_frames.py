"""从停止按钮到 Servo 合成帧，检查中断收尾的布局和阅读位置。"""

import pytest
from PyQt5.QtCore import QEvent, QObject, QPoint, Qt

from tests.perf.conftest import compact_output_plugin  # noqa: F401
from tests.ui.test_unified_session_flow import flow  # noqa: F401

pytestmark = pytest.mark.ui


def _start_reply(flow, monkeypatch):
    chat = flow["mw"]
    monkeypatch.setattr(chat, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    chat._create_new_session(close_history=True, force_in_place=True)
    sid = chat._current_session_id
    flow["seeded"].add(sid)
    chat._on_send_clicked("测试中断")
    qt = flow["qtbot"]
    qt.waitUntil(lambda: sid in flow["engines"] and flow["engines"][sid].is_streaming)
    qt.waitUntil(lambda: chat.input_area.send_btn.is_stop_mode() and chat._current_assistant_card._streaming)
    card = chat._current_assistant_card
    qt.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready))
    return chat, card


@pytest.mark.parametrize("kind", ["process", "tools", "text", "tools-missed-frame"])
def test_stop_keeps_reply_tail_at_footer(flow, compact_output_plugin, monkeypatch, kind):
    drop_frames = kind == "tools-missed-frame"
    if drop_frames:
        kind = "tools"
    qt = flow["qtbot"]
    if kind != "tools":
        settings = compact_output_plugin.get_settings_cards()[0].widget_class()
        qt.addWidget(settings)
        settings._choices["focus-summary"].click()
    chat, card = _start_reply(flow, monkeypatch)
    viewport = chat.chat_scroll_area.viewport()
    bar = chat.chat_scroll_area.verticalScrollBar()
    viewer = card.viewer
    js = viewer._run_js_sync
    # 在页面底部放色带，检查沿用上一张长卡绘制带时实际显示的像素。
    js("""
        (() => {
            const stripe = document.createElement('div');
            stripe.id = 'stop-stripe';
            stripe.style.cssText = 'position:absolute;bottom:0;left:0;width:80px;height:14px;'
                + 'background:#ff00ff;z-index:9999';
            document.body.appendChild(stripe);
        })();
    """)

    def has_tail():
        image = viewer._image
        ratio = image.devicePixelRatioF()
        row = round((viewer.height() - viewer._frame_draw_y() - 9) * ratio)
        return 0 <= row < image.height() and image.pixelColor(round(40 * ratio), row).name() == "#ff00ff"

    def position():
        footer = card._footer_bar.mapTo(viewport, QPoint()).y()
        tail = viewer.mapTo(viewport, QPoint(0, viewer.height())).y()
        # 停止过程可能同时收起插件卡片和输入托盘。相对于实际可阅读区逐帧检查。
        bottom = min(
            widget.y()
            for widget in (chat._bottom_card_container, chat._completion_container, chat._bottom_input_container)
            if widget.isVisible() and widget.height()
        ) - viewport.mapTo(chat, QPoint()).y()
        return bottom - footer, bottom - tail, bar.maximum() - bar.value()

    frames = []

    class Watch(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Paint:
                frames.append((position(), viewer.height(), has_tail()))
            return False

    watch = Watch()
    try:
        if kind == "text":
            card.append_text("这是尚未结束的长回复。\n\n" * 90 + "保留末行")
        else:
            for index in range(18):
                if kind == "process":
                    card.append_text("正在核对本轮的执行结果。\n\n" * 4, output_phase="process")
                else:
                    card.start_new_thinking_block()
                    card.append_reasoning("检查工具返回的内容。")
                card.append_tool_result(
                    tool_call_id=f"cmd-{index}",
                    tool_name="bash",
                    arguments={"command": "echo ok"},
                    result="执行完成。",
                    success=True,
                )
            if kind == "process":
                card.append_text("保留末行")
            else:
                card.update_tool_streaming("active", "bash", {"command": "echo working"})
        if kind != "tools":
            qt.waitUntil(lambda: bool(js("document.body.textContent.includes('保留末行')")))
        else:
            qt.waitUntil(lambda: bool(js("document.querySelector('[data-tool-call-id=active]') !== null")))
        qt.waitUntil(lambda: viewer.height() > viewport.height() and bar.maximum() > 0)
        bar.setValue(bar.maximum())
        qt.waitUntil(
            lambda: bool(
                viewer.height() == js("document.body.offsetHeight") + 2
                and card.is_layout_height_settled()
                and card.height() == card.sizeHint().height()
                and bar.value() == bar.maximum()
                and viewer._band_pending is None
                and has_tail()
            )
        )
        before = position()
        opened = viewer.height()
        dropped = []
        if drop_frames:
            present = viewer._present_frame

            def miss_first_batch(pixels, width, height, *args, **kwargs):
                # 模拟合成器在标记有效期间丢掉新尺寸的帧，之后没有额外输入或滚动。
                if viewer.__dict__.get("_await_stop_stamp") and height < round(opened * viewer.devicePixelRatioF()):
                    dropped.append(height)
                    viewer._send("presented")
                    return
                return present(pixels, width, height, *args, **kwargs)

            monkeypatch.setattr(viewer, "_present_frame", miss_first_batch)

        viewer.installEventFilter(watch)
        card.installEventFilter(watch)
        qt.mouseClick(chat.input_area.send_btn, Qt.LeftButton)
        assert not chat._is_streaming and not card._streaming
        qt.waitUntil(
            lambda: bool(
                frames
                and frames[-1][1] == viewer.height() < opened - 100
                and not viewer._final_render_pending
                and viewer._band_pending is None
                and viewer._image_y == viewer._paint_y
                and has_tail()
            )
        )
        qt.wait(160)
        assert bool(dropped) == drop_frames
        assert not viewer._finish_defer_timer.isActive()
        assert {height for _, height, _ in frames} <= {opened, viewer.height()}, frames
        assert all(
            abs(footer - before[0]) <= 1 and abs(tail - before[1]) <= 1 and not gap and stripe
            for (footer, tail, gap), _, stripe in frames
        ), (before, frames)
        assert bar.maximum() > 0 if kind == "text" else bar.maximum() == 0
        if kind != "tools":
            assert js("document.body.textContent.includes('保留末行')")
        if kind != "text":
            assert js("document.querySelector('.dfx-group-button').getAttribute('aria-expanded')") == "false"
    finally:
        viewer.removeEventFilter(watch)
        card.removeEventFilter(watch)
        js("document.getElementById('stop-stripe')?.remove()")


def test_stop_preserves_reading_position(flow, compact_output_plugin, monkeypatch):
    chat, card = _start_reply(flow, monkeypatch)
    qt = flow["qtbot"]
    area = chat.chat_scroll_area
    bar = area.verticalScrollBar()
    viewer = card.viewer
    js = viewer._run_js_sync
    card.append_text("保留阅读位置。\n\n" * 70)
    card.start_new_thinking_block()
    card.append_reasoning("检查最后一步。")
    card.update_tool_streaming("active", "bash", {"command": "echo working"})
    qt.waitUntil(lambda: bool(js("document.querySelector('.dfx-group-body[data-live]') !== null")))
    qt.waitUntil(lambda: bar.maximum() > 1000 and card.is_layout_height_settled())
    chat._mark_user_scroll_input()
    bar.setValue(120)
    qt.waitUntil(lambda: not chat._should_follow_bottom() and viewer._paint_y == 0 and viewer._band_pending is None)
    position = viewer.mapTo(area.viewport(), QPoint()).y()
    changes = []
    bar.valueChanged.connect(changes.append)
    try:
        qt.mouseClick(chat.input_area.send_btn, Qt.LeftButton)
        qt.waitUntil(lambda: bool(js("document.querySelector('.dfx-group-body[data-group-hidden]') !== null")))
        qt.waitUntil(lambda: viewer.height() == js("document.body.offsetHeight") + 2)
        qt.wait(160)
        assert not changes
        assert viewer.mapTo(area.viewport(), QPoint()).y() == position
    finally:
        bar.valueChanged.disconnect(changes.append)


def test_stop_mid_reveal_keeps_received_text(flow, compact_output_plugin, monkeypatch):
    chat, card = _start_reply(flow, monkeypatch)
    qt = flow["qtbot"]
    viewer = card.viewer
    js = viewer._run_js_sync
    card.append_text("这是尚在逐字显示的内容。\n\n" * 90 + "已接收的最后一段")
    qt.waitUntil(lambda: bool(js("!!window._v2tw?.buf")))
    epoch = viewer._geometry_epoch
    qt.mouseClick(chat.input_area.send_btn, Qt.LeftButton)
    # 流式排版中尚未交给 Qt 的高度不能覆盖已经提交的最终排版。
    assert not viewer._accept_geometry_report(["100", "0", "100", "0", "12", "0", str(viewer.width()), str(epoch)])
    qt.waitUntil(lambda: bool(js("document.body.textContent.includes('已接收的最后一段')")))
    assert js("!window._v2tw.raf && !window._v2tw.buf")
    assert js("document.body.textContent.split('这是尚在逐字显示的内容。').length") == 91
    qt.waitUntil(lambda: viewer.height() == js("document.body.offsetHeight") + 2)
    bar = chat.chat_scroll_area.verticalScrollBar()
    qt.waitUntil(lambda: bar.value() == bar.maximum() > 0)
