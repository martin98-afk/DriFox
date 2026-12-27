# -*- coding: utf-8 -*-
"""回归测试：v2 通道下工具运行框纳入块系统（不再走 JS 注入裸节点）。

背景（2026-10-31 用户反馈）：工具运行框出现后到完成框之间会「消失一阵」，
且运行框位置会在思考块上下跳动。根因是两套节点体系混排：运行框是 JS 注入的
裸节点（非 data-block-wrapper），完成框是 patchBlocks 管理的块节点；为共存堆了
每批去重删除、插入位置绕开裸节点、dirty 保护等补丁。

修复：运行框写成 ``tool_streaming`` 块进 ``_content_data``，由块级 diff 管位置
与内容；``append_tool_result`` 把同 id 的 streaming 块换成 ``tool_result`` 块，
一次替换同帧完成；v2 下不再执行任何 JS 注入。

本测试覆盖 Python 侧不变量（viewer 用无头桩）：
  1. ``update_tool_streaming`` → 写入/原位替换 ``tool_streaming`` 块，零 JS 调用；
  2. 同 id 多次更新 → 块数量不增，preview/进度就地更新；
  3. ``append_tool_result`` → streaming 块消失、tool_result 块出现，仍零 JS 注入；
  4. ``remove_tool_streaming`` → 块被移除。
"""

import sys

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication


def _ensure_qapp():
    return QApplication.instance() or QApplication(sys.argv)


class _StubViewer:
    """v2 通道 viewer 桩：记录调度与 JS 调用，不碰 WebEngine。"""

    def __init__(self):
        self._render_v2 = True
        self._streaming = True
        self._restore_finished_ids = None
        self._schedule_render_calls = []
        self.js_calls = []
        self._tool_target_id = "tool-content"
        self._tool_compact_mode = True
        self._lazy_markdown_cb = None

    def _schedule_render(self, immediate=False):
        self._schedule_render_calls.append(bool(immediate))

    def page(self):
        return self

    def runJavaScript(self, js_code):
        self.js_calls.append(js_code)


def _make_card():
    from plugins.qt_frontend.widgets.message_card import MessageCard

    _ensure_qapp()
    card = MessageCard(role="assistant")
    card._lazy_rendered = True
    card.viewer = _StubViewer()
    return card


def _types(card):
    return [b.get("type") for b in card._content_data if isinstance(b, dict)]


def _streaming_blocks(card):
    return [
        b
        for b in card._content_data
        if isinstance(b, dict) and b.get("type") == "tool_streaming"
    ]


def test_update_tool_streaming_writes_block_without_js():
    card = _make_card()
    card.update_tool_streaming("call_1", "bash", {"command": "echo hi"})

    blocks = _streaming_blocks(card)
    assert len(blocks) == 1, f"应写入 1 个 tool_streaming 块，实际 {_types(card)}"
    block = blocks[0]
    assert block["tool_call_id"] == "call_1"
    assert block["name"] == "bash"
    assert block["completed"] is False
    assert card.viewer.js_calls == [], "v2 下运行框不得再走 JS 注入"
    assert card.viewer._schedule_render_calls, "首次出现应触发渲染调度"


def test_repeated_updates_replace_in_place():
    card = _make_card()
    card.update_tool_streaming("call_1", "bash", {"command": "echo"})
    card.update_tool_streaming("call_1", "bash", {"command": "echo hi"})
    card.update_tool_streaming("call_1", "bash", {"command": "echo hi", "timeout": 30})

    blocks = _streaming_blocks(card)
    assert len(blocks) == 1, f"同 id 更新不得累积副本：{_types(card)}"
    assert "命令" in blocks[0]["preview"] or blocks[0]["preview"], "预览文本应就位"
    assert card.viewer.js_calls == []


def test_finish_tool_streaming_marks_completed():
    card = _make_card()
    card.update_tool_streaming("call_1", "bash", {"command": "echo hi"})
    card.finish_tool_streaming("call_1", "bash", {"command": "echo hi"})

    blocks = _streaming_blocks(card)
    assert len(blocks) == 1
    assert blocks[0]["completed"] is True
    assert card.viewer.js_calls == []


def test_append_tool_result_replaces_streaming_block_without_js():
    card = _make_card()
    card.update_tool_streaming("call_1", "bash", {"command": "echo hi"})
    card.finish_tool_streaming("call_1", "bash", {"command": "echo hi"})

    card.append_tool_result(
        tool_name="bash",
        arguments={"command": "echo hi"},
        result="hi\n",
        success=True,
        tool_call_id="call_1",
    )

    assert _streaming_blocks(card) == [], "完成后不得残留 tool_streaming 块（否则重复/顺序错乱）"
    assert "tool_result" in _types(card), f"应写入 tool_result 块：{_types(card)}"
    assert card.viewer.js_calls == [], "v2 下完成框由补丁渲染，不得注入 JS"
    assert "call_1" in card._finished_streaming_ids


def test_remove_tool_streaming_drops_block():
    card = _make_card()
    card.update_tool_streaming("call_1", "bash", {"command": "echo hi"})
    assert len(_streaming_blocks(card)) == 1

    card.remove_tool_streaming("call_1")
    assert _streaming_blocks(card) == [], "移除后不得残留运行框块"
    assert card.viewer.js_calls == []


def test_repeated_progress_and_late_finish_do_not_requeue(qapp):
    from plugins.qt_frontend.widgets.render.block_render import block_key
    from plugins.qt_frontend.widgets.render.blocks import RenderCtx

    card = _make_card()
    card.update_tool_streaming("a", "read", {"_path": "a.txt", "_args_len": 18})
    preview = _streaming_blocks(card)[0]
    ctx = RenderCtx(streaming=True)
    before = block_key(preview, ctx, completed=False)
    card.viewer._schedule_render_calls.clear()
    card.update_tool_streaming("a", "read", {"_path": "a.txt", "_args_len": 18})
    assert not card.viewer._schedule_render_calls
    card.finish_tool_streaming("a", "read", {"_args_len": 18})
    assert block_key(preview, ctx, completed=False) != before
    card.append_tool_result("read", {"path": "a.txt"}, "ok", True, "a")
    card.viewer._schedule_render_calls.clear()
    card.finish_tool_streaming("a", "read", {"path": "a.txt"})
    assert not card.viewer._schedule_render_calls and not _streaming_blocks(card)


def test_running_blocks_preserve_parallel_call_order(qapp):
    card = _make_card()
    card.update_tool_streaming("a", "read", {"path": "a"})
    card.update_tool_streaming("b", "read", {"path": "b"})
    card.update_tool_streaming("a", "read", {"path": "updated"})
    card._content_data.append({"type": "text", "text": "后续正文"})
    card.append_tool_result("read", {"path": "b"}, "b", True, "b")
    card.append_tool_result("read", {"path": "updated"}, "a", False, "a")
    assert [b.get("tool_call_id") for b in card._content_data if b.get("type") == "tool_result"] == ["a", "b"]
    assert card._content_data[-1]["text"] == "后续正文"


def test_pending_preview_keeps_result_cache_and_custom_fallback(qapp, monkeypatch):
    from plugins.qt_frontend.widgets import message_card

    card = _make_card()
    card.viewer._tool_md_cache = {}
    card.append_tool_result("read", {"path": "a.txt"}, "ok", True, "a")
    expected = card._build_incremental_md()
    calls = []
    convert = message_card.engine_messages.content_to_markdown

    def tracked(blocks, **options):
        calls.append(blocks)
        return convert(blocks, **options)

    monkeypatch.setattr("plugins.conversation_engine.core.conversation.message_content.content_to_markdown", tracked)
    card.update_tool_streaming("b", "read", {"path": "b.txt"})
    assert card._build_incremental_md() == expected
    assert not calls
    card._content_data.append({"type": "custom", "custom_type": "test"})
    assert card._build_incremental_md() == convert(card._content_data)
    assert calls == [card._content_data]


def test_parallel_previews_replace_cache_entries_until_results_arrive(qapp):
    from plugins.qt_frontend.widgets.render import BlockCache, RenderCtx
    from plugins.qt_frontend.widgets.render.message_render import render_message

    cache = BlockCache()
    ctx = RenderCtx(streaming=True)
    blocks = [
        {"type": "tool_streaming", "name": "read", "tool_call_id": cid, "preview": cid}
        for cid in ("first", "second")
    ]
    first = render_message(blocks, ctx, cache=cache).content
    for n in range(12):
        blocks[1]["preview"] = f"更新 {n}"
        current = render_message(blocks, ctx, cache=cache).content
        assert current[0] is first[0] and blocks[1]["preview"] in current[1].html
        assert len(cache) == 2
    for i in (1, 0):
        blocks[i] = dict(type="tool_result", name="read", tool_call_id=blocks[i]["tool_call_id"],
                         arguments={"path": "notes.txt"}, content="ok", success=True)
        updated = render_message(blocks, ctx, cache=cache).content
        assert updated[i].key != current[i].key
        assert "tool-streaming-block" not in updated[i].html
        assert render_message(blocks, ctx, cache=cache).content[i] is updated[i]
        assert len(cache) == 2
