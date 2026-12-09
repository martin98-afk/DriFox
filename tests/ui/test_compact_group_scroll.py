"""在真实聊天列表中，手动折叠上方分组应保留标题的阅读位置。"""
import pytest
from PyQt5.QtCore import QEvent, QObject, QPoint, Qt
from tests.perf.conftest import compact_output_plugin  # noqa: F401


@pytest.mark.ui
@pytest.mark.usefixtures("compact_output_plugin")
def test_upper_group_keeps_reading_position(ui_app, qtbot):
    from PyQt5 import sip

    from app.widgets.ui_helpers import delete_widgets_from_layout
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    mw = ui_app["chat_window"]
    area = mw.chat_scroll_area
    bar = area.verticalScrollBar()
    _reset_to_empty_session(mw)
    qtbot.wait(900)
    card = mw._append_assistant_message()
    try:
        assert card._footer_stat_context()["main_widget"] is mw
        assert not any(
            getattr(mw.chat_layout.itemAt(i).widget(), "_is_welcome", False)
            for i in range(mw.chat_layout.count())
        )
        assert card._output_mode.id == "compact"
        qtbot.waitUntil(lambda: card.viewer._is_js_ready)
        card.start_streaming_anim()
        card.append_reasoning("这是第一段思考。" * 30)
        card.append_text("这里是第一段正文。\n\n" * 65)
        card.start_new_thinking_block()
        card.append_reasoning("这是第二段思考。")
        card.append_text("这里是第二段正文。\n\n")
        card.finish_streaming()
        qtbot.waitUntil(lambda: bar.maximum() > 300)
        qtbot.wait(750)
        viewer = card.viewer
        header = QPoint(65, 17)

        def header_y():
            return viewer.mapTo(area.viewport(), header).y()

        bar.setValue(bar.value() + header_y() - 120)
        assert 0 <= header_y() < area.viewport().height() // 2
        initial_y = header_y()
        collapsed = viewer.height()
        target = viewer
        heights = []
        viewer.groupHeightChanged.connect(heights.append)
        reduce_motion = viewer._run_js_sync("matchMedia('(prefers-reduced-motion: reduce)').matches")
        qtbot.mouseClick(target, Qt.LeftButton, pos=header)
        qtbot.waitUntil(lambda: viewer.height() > collapsed + 10)
        qtbot.wait(350)
        opened = viewer.height()
        if not reduce_motion:
            assert any(collapsed + 1 < h < opened - 1 for h in heights), heights
        heights.clear()
        assert abs(header_y() - initial_y) <= 1
        bar.setValue(bar.maximum())
        bar.setValue(bar.value() + header_y() - initial_y)
        positions = []
        bar.valueChanged.connect(positions.append)
        avatar = card._identity_header._avatar
        viewport = area.viewport()
        initial_avatar_y = avatar.mapTo(viewport, QPoint()).y()
        frames = []

        class Watch(QObject):
            def eventFilter(self, obj, event):
                if event.type() == QEvent.Paint:
                    frames.append((avatar.mapTo(viewport, QPoint()).y(), card.height(), viewer.height()))
                return False

        watch = Watch()
        widgets = (card, avatar, mw.chat_container, viewport, viewer)
        for widget in widgets:
            widget.installEventFilter(watch)
        try:
            qtbot.mouseClick(target, Qt.LeftButton, pos=header)
            qtbot.waitUntil(lambda: abs(viewer.height() - collapsed) <= 2)
            qtbot.wait(400)
            if not reduce_motion:
                assert any(collapsed + 1 < h < opened - 1 for h in heights), heights
            assert not positions, positions
            assert abs(header_y() - initial_y) <= 1
            assert frames and all(abs(y - initial_avatar_y) <= 1 for y, _, _ in frames), sorted(set(frames))
            assert all(h >= card.height() - 1 and vh >= collapsed - 1 for _, h, vh in frames), sorted(set(frames))
        finally:
            for widget in widgets:
                widget.removeEventFilter(watch)
            bar.valueChanged.disconnect(positions.append)
    finally:
        delete_widgets_from_layout([card], mw.chat_layout)
        qtbot.waitUntil(lambda: sip.isdeleted(card))


@pytest.mark.ui
def test_servo_card_height_after_content_recovers_and_tool_folds(ui_app, qtbot):
    from tests.ui.test_history_first_paint import _reset_to_empty_session, _seed_history

    mw = ui_app["chat_window"]
    _reset_to_empty_session(mw)
    messages = [
        {"role": "user", "content": "测试高度"},
        {"role": "assistant", "content": "一段正文。\n\n" * 24, "model_name": "test"},
    ]
    sid = _seed_history(mw, messages, "card-height")
    mw._switch_to_session_by_id(sid)
    qtbot.waitUntil(lambda: bool(len(mw._batch_cards) > 1 and mw._batch_cards[1]))
    card = mw._batch_cards[1][0]
    qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready and card.is_layout_height_settled()))
    viewer = card.viewer
    # Qt 会先提交 viewer 高度，随后一拍才更新父布局。
    qtbot.waitUntil(lambda: card.height() == card.sizeHint().height() and card.height() > viewer.height())
    overhead = card.height() - viewer.height()
    viewer._run_js_sync("""
        const cp = document.getElementById('content-placeholder');
        cp.innerHTML = '<div class="cm-collapsible" data-expanded="true">' +
            '<button class="cm-collapsible__summary">收起</button>' +
            '<div class="cm-collapsible__body" style="height:1200px"><pre>diff</pre></div></div>';
        reportHeight();
    """)
    qtbot.waitUntil(lambda: viewer.height() >= 1200 and card.height() == overhead + viewer.height())
    before = viewer.height()
    commits = []
    card.heightChanged.connect(commits.append)
    viewer._run_js_sync("""
        cp.style.display = 'none';
        reportHeight();
        cp.style.display = '';
        reportHeight();
    """)
    qtbot.wait(800)
    assert viewer.height() == before and all(h == before for h in commits)
    measured = []
    viewer.groupHeightChanged.connect(measured.append)
    viewer._run_js_sync("cp.querySelector('button').click();")
    def height_matches():
        return bool(measured and measured[-1] < 100 and viewer.height() == measured[-1] and card.height() == overhead + measured[-1])

    qtbot.waitUntil(height_matches)
    assert viewer.height() < 100
    assert card.is_layout_height_settled()


@pytest.mark.ui
def test_long_process_group_releases_chat_height(ui_app, qtbot, compact_output_plugin):
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    settings = compact_output_plugin.get_settings_cards()[0].widget_class()
    qtbot.addWidget(settings)
    settings._choices["focus-summary"].click()
    mw = ui_app["chat_window"]
    _reset_to_empty_session(mw)
    card = mw._append_assistant_message()
    card.start_streaming_anim()
    card.append_text("过程正文分段。\n\n" * 180, output_phase="process")
    card.append_text("这是最终总结。", output_phase="final")
    card.finish_streaming()
    qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready))
    viewer = card.viewer
    js = viewer._run_js_sync
    bar = mw.chat_scroll_area.verticalScrollBar()
    qtbot.waitUntil(lambda: js("!!document.querySelector('.dfx-group-button')"))
    qtbot.waitUntil(
        lambda: (
            40 < viewer.height() == js("document.body.scrollHeight") + 2 and card.height() == card.sizeHint().height()
        )
    )
    initial = (viewer.height(), card.height(), bar.maximum())
    js("document.querySelector('.dfx-group-button').click()")
    qtbot.waitUntil(lambda: viewer.height() > 4000 and card.height() == card.sizeHint().height())
    bar.setValue(bar.maximum())
    qtbot.waitUntil(lambda: viewer._paint_y > 0 and viewer._band_pending is None)
    mw._mark_user_scroll_input()
    bar.setValue(bar.minimum())
    qtbot.waitUntil(lambda: viewer._paint_y == 0 and viewer._band_pending is None)
    js("document.querySelector('.dfx-group-button').click()")

    def collapsed():
        dims = js(
            "[document.body.scrollHeight, document.body.offsetHeight, document.querySelector('.dfx-group-body').offsetHeight]"
        )
        assert dims[-1] == 0
        assert abs(viewer.height() - initial[0]) <= 2, (dims, initial, viewer.height(), card.height(), bar.maximum())
        assert abs(card.height() - initial[1]) <= 2 and abs(bar.maximum() - initial[2]) <= 2

    qtbot.waitUntil(collapsed)


@pytest.mark.ui
def test_tool_group_collapse_while_reading_near_bottom(ui_app, qtbot, compact_output_plugin):
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    settings = compact_output_plugin.get_settings_cards()[0].widget_class()
    qtbot.addWidget(settings)
    settings._choices["focus-summary"].click()
    mw = ui_app["chat_window"]
    _reset_to_empty_session(mw)
    previous = mw._append_assistant_message()
    previous.start_streaming_anim()
    previous.append_text("已经完成的上一条回复。\n\n" * 60, output_phase="final")
    previous.finish_streaming()
    card = mw._append_assistant_message()
    card.start_streaming_anim()
    for i in range(10):
        card.append_tool_result(
            tool_call_id=f"cmd-{i}", tool_name="shell", arguments={"command": "pwd"}, result="ok", success=True
        )
    card.append_text("工作目录已确认。", output_phase="final")
    card.finish_streaming()
    qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready))
    viewer = card.viewer
    js = viewer._run_js_sync
    area = mw.chat_scroll_area
    bar = area.verticalScrollBar()
    qtbot.waitUntil(lambda: bool(js("!!document.querySelector('.dfx-group-body [data-tool-call-id=cmd-9]')")))
    qtbot.waitUntil(
        lambda: (
            bar.maximum() > 500
            and viewer.height() == js("document.body.scrollHeight") + 2
            and card.height() == card.sizeHint().height()
        )
    )
    closed_height = viewer.height()
    card_closed = card.height()
    bar.setValue(bar.maximum())
    group_header = QPoint(60, 16)
    qtbot.mouseClick(viewer, Qt.LeftButton, pos=group_header)
    qtbot.waitUntil(
        lambda: bool(
            js(
                "document.querySelector('.dfx-group-button').getAttribute('aria-expanded') === 'true' && !foldFrames.size"
            )
        )
    )
    qtbot.waitUntil(
        lambda: viewer.height() > closed_height + 200 and viewer.height() == js("document.body.scrollHeight") + 2
    )
    card._update_height(viewer.height())
    assert card._height_cache[card._last_synced_width] == viewer.height()
    mw._mark_user_scroll_input()
    bar.setValue(bar.maximum() - 80)
    assert not mw._should_follow_bottom()
    # 历史卡稍后落高时，阅读位置保护会提高聊天容器的 minimumHeight。
    mw._hold_viewport_on_shrink(150, bar.value())
    assert mw.chat_container.minimumHeight() > 0
    assert area.viewport().rect().contains(viewer.mapTo(area.viewport(), group_header))
    qtbot.mouseClick(viewer, Qt.LeftButton, pos=group_header)

    def closed():
        assert viewer.height() == closed_height and card.height() == card_closed
        container = mw.chat_container
        assert container.height() <= max(container.sizeHint().height(), area.viewport().height()) + 2, (
            container.minimumHeight(),
            container.sizeHint().height(),
            container.height(),
            bar.value(),
            bar.maximum(),
        )

    qtbot.waitUntil(closed)
    assert js("document.querySelector('.dfx-group-body').offsetHeight === 0")
    card.set_resize_preview_mode(True)
    card.set_resize_preview_mode(False)
    assert viewer.height() == closed_height
