import pytest
from tests.perf.conftest import compact_output_plugin


@pytest.mark.ui
def test_fold_visible_tool_while_streaming(ui_app, qtbot, compact_output_plugin):
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    mw = ui_app["chat_window"]
    area = mw.chat_scroll_area
    bar = area.verticalScrollBar()
    _reset_to_empty_session(mw)
    card = mw._append_assistant_message()
    card.start_streaming_anim()
    for i in range(22):
        card.start_new_thinking_block()
        card.append_reasoning((f"第{i}步思考，正在检查团队任务板与仓库交接文档。") * 5)
        card.append_tool_result(
            tool_call_id=f"cmd-{i}",
            tool_name="bash",
            arguments={"command": f"echo {i}"},
            result="执行完成。",
            success=True,
        )
        qtbot.wait(40)
    card.start_new_thinking_block()
    card.append_reasoning("现在查看团队任务当前状态。")
    card.append_tool_result(
        tool_call_id="failure",
        tool_name="team_task",
        arguments={"team": "default-team"},
        result="team_task 不可用（可能团队已不存在/当前会话不在团队）。那任务板数据可能在磁盘。",
        success=False,
    )
    viewer = card.viewer
    qtbot.waitUntil(lambda: bool(viewer and viewer._is_js_ready))
    js = viewer._run_js_sync
    qtbot.waitUntil(lambda: bool(js("!!document.querySelector('.dfx-group-body [data-tool-call-id=\"failure\"]')")))
    bar.setValue(bar.maximum())

    for index, expanded in enumerate((True, False, True)):
        print("before tool toggle", js("Array.from(document.querySelectorAll('.dfx-group-body [data-tool-call-id=failure]')).map(el => [el.tagName, el.className, el.dataset.expanded, !!el.querySelector('.tool-block__summary')])"))
        desired = "true" if expanded else "false"
        state = js("document.querySelector('.dfx-group-body [data-tool-call-id=failure]')?.dataset.expanded || ''")
        if state != desired:
            js("document.querySelector('.dfx-group-body [data-tool-call-id=failure] .tool-block__summary').click()")
        print("after tool toggle", js("Array.from(document.querySelectorAll('.dfx-group-body [data-tool-call-id=failure]')).map(el => [el.tagName, el.className, el.dataset.expanded, el.dataset.lazyBody, el.dataset.lazyLoading])"))
        assert js("document.querySelector('.dfx-group-body [data-tool-call-id=failure]')?.dataset.expanded || ''") == desired
        qtbot.wait(160)
        card.start_new_thinking_block()
        card.append_reasoning(f"继续检查任务板状态，第{index}轮。")
        card.append_tool_result(
            tool_call_id=f"late-{index}",
            tool_name="bash",
            arguments={"command": f"echo late-{index}"},
            result="后续输出。",
            success=True,
        )
        qtbot.wait(120)
        bar.setValue(bar.maximum())

    qtbot.wait(300)
    dims = js("""(() => {
        const panel = document.querySelector('.dfx-group-body');
        const items = panel.firstElementChild;
        const last = items.lastElementChild;
        const pr = panel.getBoundingClientRect();
        const lr = last.getBoundingClientRect();
        return [pr.bottom - lr.bottom, document.body.offsetHeight,
                document.querySelector('[data-tool-call-id=\"failure\"]')?.dataset.expanded];
    })()""")
    print("stream-fold-dims", dims, viewer.height(), viewer._paint_y, viewer._image_y, viewer._band_pending)
    assert card._streaming
    assert dims[2] == "true"
    assert dims[0] <= 8
    assert abs(viewer.height() - dims[1]) <= 2
    assert viewer._paint_y == viewer._image_y and viewer._band_pending is None
