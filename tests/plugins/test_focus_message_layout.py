from pathlib import Path

import pytest

from plugins.qt_frontend.contracts.message_layout import layout_items
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry


@pytest.fixture
def focus(qapp):
    registry = UIPluginRegistry()
    name = "system-message-output"
    assert registry.load_plugin(name, Path(__file__).resolve().parents[2] / "plugins" / name)
    try:
        yield registry.get_ui_module("message_output:focus-summary")
    finally:
        registry.unload_plugin(name)


def test_streaming_plan(focus):
    blocks = [
        {"type": "text", "text": "检查中", "_output_phase": "process"},
        {"type": "tool_streaming", "name": "edit", "arguments": {"path": "private"}},
        {"type": "text", "text": "已收到"},
    ]
    kinds = ("body", "body", "body")
    items = layout_items(kinds, blocks)
    assert tuple(items[1]) == ("tool", "process", "edit", "running")
    assert focus.layout(kinds, streaming=True, items=items) == ()  # 简洁模式会将编辑工具留在正文
    blocks[1].update(type="tool_result", success=False)
    assert focus.layout(kinds, streaming=False, items=layout_items(kinds, blocks)) == ((0, 2, False),)


def test_live_phase_boundaries_match_reopened_history(focus, qtbot):
    from plugins.conversation_engine.core.conversation.message_content import group_messages_for_display, to_api_message
    from plugins.conversation_engine.core.workers.model_exchange import ModelExchange
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.ui_helpers import render_batch_to_assistant_card

    live = MessageCard(role="assistant")
    replay = MessageCard(role="assistant")
    for card in (live, replay):
        qtbot.addWidget(card)
        card._output_mode = focus

    history = [{"role": "user", "content": "检查项目"}]
    for phase, body in [("process", "正在检查"), ("final", "第一段总结\n\n第二段总结"),
                        ("stop_continuation", "续轮核实"), ("stop_continuation", "续轮答复")]:
        live.append_text(body[:2])
        live.append_text(body[2:])
        live.finish_output_phase(phase)
        original = [{"role": "assistant", "content": body}]
        tagged = ModelExchange._display_sequence(original, phase)
        assert original == [{"role": "assistant", "content": body}]
        assert "_output_phase" not in to_api_message(tagged[0])
        history.extend(tagged)
        if phase == "final":
            history.append({"role": "user", "content": "继续", "_hook_event": "Stop"})
        if phase == "process" or body == "续轮核实":
            tid = "call-" + phase
            live.append_tool_result("read", {}, "完成", True, tool_call_id=tid)
            history.append({"role": "tool", "tool_call_id": tid, "name": "read", "content": "完成"})
    live.finish_streaming()
    _, batch = group_messages_for_display(history)
    render_batch_to_assistant_card(replay, batch, immediate_render=False)
    for card in (live, replay):
        blocks = card._content_data
        assert [b["text"] for b in blocks if b["type"] == "text"] == [
            "正在检查", "第一段总结\n\n第二段总结", "续轮核实", "续轮答复"]
        items = layout_items(("body",) * len(blocks), blocks)
        assert focus.layout(tuple(i.kind for i in items), items=items, streaming=False) == (
            (0, 2, False), (4, 5, False))


def test_legacy_history_without_phase_folds_process(focus, qtbot):
    """v0.8.0 前落库的会话没有 _output_phase：过程说明仍要折叠，最终答复保留。"""
    from plugins.conversation_engine.core.conversation.message_content import group_messages_for_display
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.ui_helpers import render_batch_to_assistant_card

    history = [
        {"role": "user", "content": "检查项目"},
        {"role": "assistant", "content": "先看目录", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "list", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "name": "list", "content": "a.py"},
        {"role": "assistant", "content": "最终答复"},
        {"role": "user", "content": "继续", "_hook_event": "Stop"},
        {"role": "assistant", "content": "续轮正文"},
    ]
    batch = group_messages_for_display(history)[1]
    card = MessageCard(role="assistant")
    qtbot.addWidget(card)
    card._output_mode = focus
    render_batch_to_assistant_card(card, batch, immediate_render=False)
    blocks = card._content_data
    assert [(b["type"], b.get("_output_phase")) for b in blocks if b["type"] == "text"] == [
        ("text", "process"), ("text", "final"), ("text", "stop_continuation")]
    kinds = tuple("reasoning" if b.get("type") == "reasoning" else "body" for b in blocks)
    items = layout_items(kinds, blocks)
    assert focus.layout(tuple(i.kind for i in items), items=items, streaming=False) == ((0, 2, False),)


def test_qt_process_with_multiple_markdown_elements(focus, qtbot):
    from plugins.qt_frontend.widgets.markdown_block_viewer import MarkdownBlockViewer

    viewer = MarkdownBlockViewer()
    qtbot.addWidget(viewer)
    viewer._output_mode = focus
    viewer._streaming = False
    source = [
        {"type": "text", "text": "进度\n\n> 引文", "_output_phase": "process"},
        {"type": "text", "text": "旧版正文"},
        {"type": "reasoning", "content": "检查"},
        {"type": "text", "text": "总结", "_output_phase": "final"},
    ]
    items = [b for _, b in viewer._planned_items(source)]
    assert [b["type"] for b in items] == ["group", "html", "group", "html"]
    assert len(items[0]["members"]) == 2
    assert "旧版正文" in items[1]["html"] and "总结" in items[3]["html"]
    group = viewer._build_block_widget(items[0])
    qtbot.addWidget(group)
    assert not group.opened
    group.header.click()
    assert group.opened and len(group._widgets) == len(items[0]["members"])
    group.header.click()
    assert not group.opened


def test_compact_until_whole_reply_finishes(focus, qtbot):
    from PyQt5.QtWidgets import QWidget
    from plugins.qt_frontend.widgets.markdown_block_viewer import CompactActivityGroup, MarkdownBlockViewer

    owner = QWidget()
    qtbot.addWidget(owner)
    owner._output_mode = focus
    owner._content_data = []
    viewer = MarkdownBlockViewer(owner)
    source = owner._content_data
    source.extend([{"type": "reasoning", "content": "检查"},
                   {"type": "text", "text": "正在读取", "_output_phase": "process"}])
    viewer.set_markdown("<think>检查</think>正在读取")
    first = viewer._widgets[0]
    assert isinstance(first, CompactActivityGroup) and "思考" in first.header.text()
    first.header.click()
    assert first.opened
    source.extend([{"type": "text", "text": "最后总结", "_output_phase": "final"},
                   {"type": "text", "text": "续轮答复", "_output_phase": "stop_continuation"}])
    viewer.set_markdown("<think>检查</think>正在读取\\n\\n最后总结\\n\\n续轮答复")
    assert viewer._widgets[0] is first and first.opened
    assert "正在读取" in viewer._widgets[1].text()
    viewer.finish_streaming()
    group, summary, continuation = viewer._widgets
    assert isinstance(group, CompactActivityGroup) and group is not first
    assert "执行过程" in group.header.text() and not group.opened
    assert "最后总结" in summary.text() and "续轮答复" in continuation.text()
    group.header.click()
    assert group.opened and "正在读取" in group._widgets[1].text()


def test_web_phase_only_change_replans(focus, monkeypatch):
    from plugins.qt_frontend.widgets.render import RenderCtx
    from tests.widgets.test_block_render_v2_wiring import _make_viewer

    blocks = [{"type": "text", "text": "过程说明"}, {"type": "text", "text": "总结"}]
    ctx = RenderCtx(streaming=False, compact=True, inline_groups=True)
    viewer = _make_viewer(monkeypatch, blocks, streaming=False, ctx=ctx)
    viewer._output_mode = focus
    assert viewer._perform_update_v2()
    assert 'window._applyMessageGroups([],false,"focus-summary")' in viewer._page.js_calls[-1]
    blocks[0]["_output_phase"] = "process"
    assert viewer._perform_update_v2()
    assert 'window._applyMessageGroups([[0,1,false,"执行过程",""]],false,"focus-summary")' in viewer._page.js_calls[-1]


def test_stop_hook_live_phases_match_session_messages(qapp):
    import queue

    from tests.core.test_plugin_changed_idle_reinject import _make_worker

    worker = _make_worker(queue.Queue())
    phases = []
    from tests.runtime_probe import drive
    worker._owner.output_phase_finished.connect(phases.append,mode="direct")

    def inject(event, messages, session_messages, data):
        if event == "Stop":
            hook = {"role": "user", "_hook_event": "Stop", "content": "继续核实"}
            messages.append(hook)

    replies = iter([("先检查", True), ("总结", False), ("续轮核实", True), ("续轮答复", False)])

    def model_call(messages, **kwargs):
        body, uses_tool = next(replies)
        assert all("_output_phase" not in message for message in messages)
        worker._response_chunks = [body]
        if uses_tool:
            worker._current_tool_calls[body]=dict(id=body,function=dict(name="sample",arguments="{}"))
        return uses_tool, False

    worker._make_api_call = model_call
    worker._owner._tools=[{"function":{"name":"sample"}}]
    worker._owner._invoke=lambda *_: dict(ok=True,content="done")
    worker._owner._assistant_hook = inject
    drive(worker)
    assert phases == ["process", "final", "stop_continuation", "stop_continuation"]
    saved = worker._owner._current_session_messages
    assert [msg["_output_phase"] for msg in saved if msg["role"] == "assistant"] == phases


def test_context_activity_live_replay_and_render(focus, qtbot):
    from plugins.conversation_engine.core.conversation.message_content import group_messages_for_display, to_api_message
    from plugins.qt_frontend.widgets.markdown_block_viewer import MarkdownBlockViewer
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.render.blocks import RenderCtx
    from plugins.qt_frontend.widgets.render.message_render import render_message
    from plugins.qt_frontend.widgets.ui_helpers import render_batch_to_assistant_card

    card = MessageCard(role="assistant")
    qtbot.addWidget(card)
    card._output_mode = focus
    card.update_context_activity({"kind": "tools", "chars": 3500})
    card.update_context_activity({"kind": "running"})
    ctx = RenderCtx(streaming=True, compact=True, inline_groups=True)
    before = render_message(card._content_data, ctx)
    assert "正在压缩上下文" in before.content[-1].html
    card.update_context_activity({"kind": "fallback", "before": 5100, "after": 2300, "secret": "private"})
    after = render_message(card._content_data, ctx, previous=before)
    assert len(after.content) == 2 and before.content[0] is after.content[0]
    assert "本地摘录" in after.content[-1].html and "private" not in str(after)
    assert "5,100 → 2,300" in after.content[-1].html and "<details" in after.content[-1].html
    assert all(r.home == "tool" and r.kind == "context_activity" for r in after.content)
    assert focus.layout(tuple(r.kind for r in after.content), streaming=True) == ((0, 2, True),)
    events = [b["event"] for b in card._content_data]
    card.append_text("最终答复", output_phase="final")
    card.finish_streaming()
    msg = {"role": "assistant", "content": "最终答复", "_output_phase": "final", "_context_activity": events}
    assert to_api_message(msg) == to_api_message({"role": "assistant", "content": "最终答复"})
    replay = MessageCard(role="assistant")
    qtbot.addWidget(replay)
    replay._output_mode = focus
    render_batch_to_assistant_card(replay, group_messages_for_display([msg])[0], immediate_render=False)
    assert replay._content_data == card._content_data
    viewer = MarkdownBlockViewer(replay)
    viewer._streaming = False
    items = viewer._planned_items(replay._content_data)
    assert len(items) == 2 and items[0][1]["type"] == "group" and not items[0][1]["opened"]
    assert "工具调用" not in items[0][1]["label"] and "最终答复" in items[1][1]["html"]
    group = viewer._build_block_widget(items[0][1])
    qtbot.addWidget(group)
    group.header.click()
    assert "本地摘录" in group._widgets[-1].text()


def test_cancel_summary_settles_row(focus, qtbot):
    from plugins.qt_frontend.widgets.message_card import MessageCard

    card = MessageCard(role="assistant")
    card._output_mode = focus
    qtbot.addWidget(card)
    card.update_context_activity({"kind": "running"})
    card.finish_streaming(force_dock_off=True)
    assert [b["event"]["kind"] for b in card._content_data] == ["interrupted"]


def test_qt_planned_code_reuses_closed_fences_until_finish(focus, qtbot):
    from plugins.qt_frontend.widgets.markdown_block_viewer import MarkdownBlockViewer

    viewer = MarkdownBlockViewer()
    qtbot.addWidget(viewer)
    viewer._output_mode = focus
    source = [{"type": "text", "text": "```html\n<p>第一段</p>\n```\n\n继续", "_output_phase": "final"}]
    original = viewer._planned_items(source)
    source[0]["text"] += "回复"
    updated = viewer._planned_items(source)
    assert updated[0][1] is original[0][1]
    assert "继续回复" in updated[1][1]["html"]
    viewer._streaming = False
    assert viewer._planned_items(source) == updated
    assert viewer._parse_cache == (None, None)
