"""在真实聊天列表中，手动折叠上方分组应保留标题的阅读位置。"""
import pytest
from PyQt5.QtCore import QEvent, QObject, QPoint, Qt
from tests.perf.conftest import compact_output_plugin  # noqa: F401


@pytest.mark.ui
@pytest.mark.usefixtures("compact_output_plugin")
def test_upper_group_keeps_reading_position(ui_app, qtbot):
    from PyQt5 import sip

    from plugins.qt_frontend.widgets.ui_helpers import delete_widgets_from_layout
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    from plugins.foundation.utils.config import Settings

    cfg = Settings.get_instance()
    prev_identity = bool(cfg.ui_message_identity.value)
    # 出厂默认关闭身份行；本用例验证折叠时头像位置不跳，需显式开启
    cfg.set(cfg.ui_message_identity, True, save=False)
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
        qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready))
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
        # 长卡从末带返回时，Qt 高度可能已到 2400px 而当前画面仍只有 13px 的骨架。
        # 等标题所在的首带和折叠后的自然高度都真正提交，再以原坐标进行鼠标点击。
        def header_ready():
            if viewer._band_pending is not None or viewer._image_y or viewer._image.height() < 40:
                return False
            height = viewer._run_js_sync(
                "!foldFrames.size && document.querySelector('.dfx-group-button')?.getAttribute('aria-expanded')"
                " === 'false' && document.body.offsetHeight"
            )
            return bool(height and abs(height + 2 - viewer.height()) <= 1 and viewer._band_pending is None)

        qtbot.waitUntil(header_ready)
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
        cfg.set(cfg.ui_message_identity, prev_identity, save=False)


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
@pytest.mark.parametrize("fold_at_bottom", [False, True])
def test_long_process_group_releases_chat_height(ui_app, qtbot, compact_output_plugin, fold_at_bottom):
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
    if not fold_at_bottom:
        mw._mark_user_scroll_input()
        bar.setValue(bar.minimum())
        qtbot.waitUntil(lambda: viewer._paint_y == 0 and viewer._band_pending is None)
    js("document.querySelector('.dfx-group-button').click()")

    def collapsed():
        dims = js(
            "[document.body.scrollHeight, document.body.offsetHeight, document.querySelector('.dfx-group-body').offsetHeight]"
        )
        assert viewer._paint_y == 0 and viewer._band_pending is None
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


@pytest.mark.ui
def test_stream_shrinks_while_servo_repeats_the_same_measurement(ui_app, qtbot, monkeypatch):
    from plugins.qt_frontend.contracts import message_layout
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    monkeypatch.setattr(message_layout, "selected_mode", lambda: message_layout.ORIGINAL)
    mw = ui_app["chat_window"]
    _reset_to_empty_session(mw)
    card = mw._append_assistant_message()
    card.start_streaming_anim()
    card.append_text("保留的正文。", output_phase="final")
    qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready))
    viewer = card.viewer
    js = viewer._run_js_sync
    qtbot.waitUntil(lambda: bool(viewer._is_js_ready and js("document.body.textContent.includes('保留的正文')")))
    js("""
        window.panel = document.createElement('div');
        panel.style.height = '800px';
        document.querySelector('#content-placeholder').appendChild(panel);
    """)
    qtbot.waitUntil(
        lambda: viewer.height() >= 800 and card.height() > viewer.height() and card.height() == card.sizeHint().height()
    )
    overhead = card.height() - viewer.height()
    try:
        js("panel.style.height = '350px'; window.repeatHeight = setInterval(reportHeight, 90)")

        def converged():
            assert viewer.height() < 600
            assert abs(viewer.height() - (viewer._document_height + 2)) <= 2
            assert abs(card.height() - overhead - viewer.height()) <= 2

        qtbot.waitUntil(converged, timeout=2500)
        assert abs(viewer.height() - int(js("document.body.scrollHeight")) - 2) <= 2
    finally:
        js("clearInterval(window.repeatHeight)")
        card.finish_streaming()


@pytest.mark.ui
def test_latest_servo_height_wins_before_qt_batch_flush(ui_app, qtbot):
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    mw = ui_app["chat_window"]
    _reset_to_empty_session(mw)
    card = mw._append_assistant_message()
    card.append_text("稳定的正文。\n\n" * 12, output_phase="final")
    qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready))
    viewer = card.viewer
    js = viewer._run_js_sync
    qtbot.waitUntil(lambda: bool(viewer._is_js_ready and js("document.body.textContent.includes('稳定的正文')")))
    qtbot.waitUntil(
        lambda: (
            viewer.height() > 200 and card.height() > viewer.height()
            and abs(viewer.height() - js("document.body.scrollHeight") - 2) <= 2
            and card.height() == card.sizeHint().height()
        )
    )
    document_height = viewer.height() - 2
    initial = (viewer.height(), card.height())
    batch = mw._height_batch
    batch.begin()
    try:
        # Servo 在同一批 IPC 中交付两份测量。第二份抵达时 Qt 尚未写入第一份。
        viewer._on_height_reported(document_height + 800)
        viewer._on_height_reported(document_height)
        batch.flush()
        assert (viewer.height(), card.height()) == initial
    finally:
        batch.end()


@pytest.mark.ui
def test_reply_tail_has_no_blank_band_after_process_folds(ui_app, qtbot, compact_output_plugin):
    """长回复折叠执行过程后，正文末行与页脚之间不应残留展开高度。"""
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    settings = compact_output_plugin.get_settings_cards()[0].widget_class()
    qtbot.addWidget(settings)
    settings._choices["focus-summary"].click()
    tm, mw = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    tm.set_workbench_visible(False, animate=False)
    tm.resize(1120, 800)
    _reset_to_empty_session(mw)
    card = mw._append_assistant_message()
    card.start_streaming_anim()
    card.append_text("当前结果说明。\n\n" * 80 + "下一步：给一份真实数据和要说的结论。", output_phase="final")
    card.append_text("这是一条执行步骤。\n\n" * 98, output_phase="process")
    card.append_text(
        "\n\n[查看最终结果](view)\n\n<ask>能改成算 P99 吗？</ask>",
        output_phase="final",
    )
    card.finish_streaming()
    qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready))
    view = card.viewer
    bar = mw.chat_scroll_area.verticalScrollBar()
    js = view._run_js_sync
    qtbot.waitUntil(
        lambda: bool(view._is_js_ready and js("document.querySelectorAll('.context-tag').length === 1")),
        timeout=12000,
    )

    def check_tail():
        assert bar.maximum() > 0
        bar.setValue(bar.maximum())
        assert view._band_pending is None and view._image_y == view._paint_y > 0
        dims = js("""(() => {
            const tail = document.querySelector('.context-tag[data-type="view"]');
            const btn = document.querySelector('.dfx-group-button');
            return [btn.getAttribute('aria-expanded'), document.body.offsetHeight,
                    document.body.getBoundingClientRect().top, tail.getBoundingClientRect().bottom,
                    document.querySelector('.dfx-group-body').offsetHeight, document.body.scrollTop];
        })()""")
        assert dims and dims[0] == "false" and dims[4:] == [0, 0], dims
        assert abs(dims[1] + 2 - view.height()) <= 2
        # 合成器平移时 DOM 保持原位，只有 CSS 分段会移动 body。
        native = getattr(view, "_plane_active", False)
        assert abs(dims[2] + (0 if native else view._image_y)) <= 1
        image_tail = dims[3] - (view._image_y if native else 0)
        assert 0 < image_tail <= view._image.height() / view.devicePixelRatioF() + 1
        bottom = view.mapTo(card, QPoint()).y() + view._image_y + image_tail
        footer = card._footer_bar.mapTo(card, QPoint()).y()
        assert 0 <= footer - bottom < 32, (footer, bottom, dims, view._image_y)
        assert abs(card.height() - card.sizeHint().height()) <= 2
        assert not card._layout_height_pinned

    qtbot.waitUntil(check_tail)
    # 模拟绝对定位的隐藏内容。它只增加滚动溢出，不应撑高整卡或让正文滚动。
    js("""
        const overflow = document.createElement('div');
        overflow.style.cssText = 'position:absolute;top:100%;height:710px;width:5px;visibility:hidden';
        document.body.appendChild(overflow);
        document.body.scrollTop = 710;
        reportHeight();
    """)
    qtbot.wait(250)
    check_tail()
    js("overflow.remove();reportHeight()")

    for width in (825, 1340):
        closed = view.height()
        js("document.querySelector('.dfx-group-button').click()")
        qtbot.waitUntil(lambda: view.height() > closed + 1000 and bool(js("!foldFrames.size && !groupReportFrame")))
        tm.resize(width, 800)
        qtbot.waitUntil(lambda: not view._resize_locked and js("innerWidth") == view.width())
        js("document.querySelector('.dfx-group-button').click()")
        qtbot.waitUntil(check_tail)

    # 切换绘制带的 JS 已投递，合成帧还未到达时隐藏页面，回来仍停留在原来的开头。
    mw._mark_user_scroll_input()
    bar.setValue(bar.minimum())
    qtbot.waitUntil(lambda: view._image_y == 0 and view._band_pending is None)
    bar.setValue(bar.maximum())
    view._sync_visible_band()
    assert view._band_pending is not None
    view.hide()
    view._freeze_page_if_hidden()
    bar.setValue(bar.minimum())
    view.show()
    qtbot.waitUntil(lambda: bool(js("innerWidth > 1 && !window._dfxBandMarker")))
    assert view._image_y == view._paint_y == 0
    assert js("document.body.getBoundingClientRect().top === 0")
    qtbot.waitUntil(check_tail)

    # 直接检查 Qt 实际画出的最后一个操作链接，防止坐标正确却仍显示旧图或空白。
    def tail_painted():
        from PyQt5.QtCore import QRect

        strip = view.grab(QRect(0, view.height() - 36, min(240, view.width()), 34)).toImage()
        assert not strip.isNull()
        # 离屏抓图可能保留透明背景。深色字形与透明黑的亮度接近，覆盖率仍明显不同。
        bg = strip.pixelColor(0, 0)
        ink = 0
        for y in range(0, strip.height(), 2):
            for x in range(0, strip.width(), 2):
                pixel = strip.pixelColor(x, y)
                if abs(pixel.alpha() - bg.alpha()) > 128 or abs(pixel.lightness() - bg.lightness()) > 30:
                    ink += 1
        assert ink >= 8, (ink, bg.getRgb())

    qtbot.waitUntil(tail_painted)


@pytest.mark.ui
def test_long_reply_keeps_alignment_and_tail_after_tab_release(ui_app, qtbot):
    """短暂切页保留卡片，持续隐藏回收后仍按角色对齐并落在长回复末尾。"""
    from PyQt5.QtWidgets import QWidget

    from tests.ui.test_history_first_paint import _reset_to_empty_session, _seed_history

    tm, mw = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(mw)
    messages = [
        {"role": "user", "content": "查看长回复"},
        {"role": "assistant", "content": "## 回归测试\n\n" + "切换后保留的正文。\n\n" * 100 + "**最后一行**"},
    ]
    mw._switch_to_session_by_id(_seed_history(mw, messages, "tab-tail"))
    stack = tm._content_area
    assert stack.currentWidget() is mw
    other = QWidget()
    stack.addWidget(other)
    bar = mw.chat_scroll_area.verticalScrollBar()

    def ready():
        assert len(mw._batch_cards) == 2 and all(mw._batch_cards)
        question, reply = [batch[0] for batch in mw._batch_cards]
        assert question.isVisible() and reply.isVisible() and reply.is_layout_height_settled()
        assert question.role == "user" and reply.role == "assistant"
        layout = mw.chat_layout
        assert 0 <= layout.indexOf(question) < layout.indexOf(reply)
        assert question.geometry().right() == layout.contentsRect().right()
        assert reply.geometry().left() == layout.contentsRect().left()
        assert 0 < bar.maximum() <= bar.value() + 2
        view = reply.viewer
        assert view._is_js_ready and view._image_y > 0 and view._band_pending is None
        tail = view._run_js_sync("document.querySelector('#content-placeholder strong')?.getBoundingClientRect().bottom")
        offset = 0 if getattr(view, "_plane_active", False) else view._image_y
        assert tail and abs(view.height() - offset - tail) < 32
        assert not reply._layout_height_pinned

    try:
        qtbot.waitUntil(ready, timeout=10000)
        original = mw._batch_cards[1][0]
        for _ in range(3):
            stack.setCurrentWidget(other)
            stack.setCurrentWidget(mw)
        qtbot.waitUntil(ready)
        assert mw._batch_cards[1][0] is original
        stack.setCurrentWidget(other)
        qtbot.waitUntil(lambda: not any(mw._batch_cards))
        assert set(mw._batch_placeholders) == {0, 1}
        stack.setCurrentWidget(mw)
        qtbot.waitUntil(ready, timeout=10000)
        assert mw._batch_cards[1][0] is not original
    finally:
        stack.setCurrentWidget(mw)
        stack.removeWidget(other)
        other.deleteLater()
        _reset_to_empty_session(mw)


@pytest.mark.ui
def test_timeline_summary_and_statuses(ui_app, qtbot, compact_output_plugin):
    """成功和失败状态点贴在各自工具图标右上角，短标题仍可查看原始摘要。"""
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    mw = ui_app["chat_window"]
    _reset_to_empty_session(mw)
    card = mw._append_assistant_message()
    card.start_streaming_anim()
    for i, success in enumerate((True, False)):
        card.append_tool_result(
            tool_call_id=f"step-{i}", tool_name="shell", arguments={"command": "pwd"}, result="result", success=success
        )
    qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready))
    js = card.viewer._run_js_sync
    qtbot.waitUntil(lambda: bool(js("document.querySelector('.dfx-group-fail') !== null")))
    assert js("document.querySelector('.dfx-group-overview').innerText") == "执行过程 · 2 次操作"
    assert js("document.querySelector('.dfx-group-fail').innerText") == "1 次失败"
    assert js("document.querySelector('.dfx-group-button').title.includes('失败')")
    assert js("getComputedStyle(document.querySelector('.dfx-group-label')).display") == "none"
    assert js("Array.from(document.querySelectorAll('.tool-status-badge'), b => b.getAttribute('aria-label'))") == [
        "已完成",
        "失败",
    ]
    assert js("""
        Array.from(document.querySelectorAll('.dfx-group-items .tool-result-icon > .tool-status-badge'), badge => {
            const icon = badge.parentElement.getBoundingClientRect();
            const dot = badge.getBoundingClientRect();
            return dot.width === 7 && dot.height === 7 &&
                Math.abs(dot.right - icon.right - 2) < 1 && Math.abs(dot.top - icon.top + 2) < 1;
        })
    """) == [True, True]
    card.finish_streaming()


@pytest.mark.ui
def test_auto_fold_during_chart_output(ui_app, qtbot, compact_output_plugin):
    """流式执行过程收起后，图表仍在接收时，首个短列表画面就要贴底。"""
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    tm, mw = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    original_size = tm.size()
    tm.resize(1080, 780)
    _reset_to_empty_session(mw)
    mw._append_user_message("探索架构并绘制架构图")
    card = mw._append_assistant_message()
    card.start_streaming_anim()
    area = mw.chat_scroll_area
    bar = area.verticalScrollBar()
    viewport = area.viewport()
    gaps = []

    class Watch(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Paint and bar.maximum() == 0:
                bottom = card.mapTo(viewport, QPoint(0, card.height())).y()
                gaps.append(viewport.height() - mw.chat_layout.contentsMargins().bottom() - bottom)
            return False

    watch = Watch()
    try:
        for i in range(16):
            card.append_tool_result(
                tool_call_id=f"step-{i}", tool_name="shell", arguments={"command": "pwd"}, result="ok", success=i != 0
            )
        qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready and bar.maximum() > 0))
        view = card.viewer
        js = view._run_js_sync
        qtbot.waitUntil(
            lambda: bar.value() == bar.maximum() > 0
            and view.height() == js("document.body.offsetHeight") + 2
            and card.height() == card.sizeHint().height()
        )
        opened = view.height()
        confirmed = []
        view.groupHeightChanged.connect(confirmed.append)
        card.installEventFilter(watch)
        card.append_text("架构图。\n\n```svg\n<svg>" + " " * 300, output_phase="final")
        qtbot.waitUntil(lambda: bool(gaps and js("document.getElementById('dfx-svg-progress')?.offsetHeight")))
        assert js("document.querySelector('.dfx-group-body').offsetHeight === 0")
        assert confirmed and confirmed[0] < opened - 200
        assert max(map(abs, gaps)) <= 2, gaps
    finally:
        card.removeEventFilter(watch)
        card.finish_streaming()
        tm.resize(original_size)
