# -*- coding: utf-8 -*-
"""协议活动块的结构段拆分 + 独立字符统计块。

背景（用户可见症状）：消息流式输出已经推进到下方，上方早已输出完的正文仍在
刷新闪烁。根因两条，均已在本组用例里锁定：

1. 含 think/tool 协议标签的活动 text 块无法走纯文本尾态（会泄漏协议源码），
   只能整块渲染；块 key 含全文指纹 → 每个 chunk 批次 ``patchBlocks(base=0,
   delete=1)`` 删掉整块重建，上方正文跟着重排重绘。
   修复：``render_blocks`` 把已闭合段拆成稳定块，未闭合尾部单独成块。
2. 字符统计节点折进「最后一块」的 key（``:cc``）：旧末块一旦变成中间块，
   后缀被摘掉 → identity 变化 → 整块删除重建。
   修复：统计节点独立成块（``CHAR_COUNT_KEY``），内容块 key 与位置无关。
"""

from __future__ import annotations

import re

import pytest

from plugins.qt_frontend.widgets.render import (
    CHAR_COUNT_KEY,
    BlockCache,
    RenderCtx,
    diff_message,
    render_message,
    visible_text,
)


def _prose(n: int = 6) -> str:
    return "已经输出完成的正文段落。" * n


def _text(mr) -> str:
    # 分段拼接处没有整块渲染中的段落空白，比较前统一去掉空白（只比文字内容）
    return re.sub(r"\s+", "", "".join(visible_text(it.html) for it in mr.content if it.key != CHAR_COUNT_KEY))


def test_closed_segments_stay_stable_when_text_grows():
    ctx = RenderCtx(streaming=True, compact=True)
    cache = BlockCache()
    head = _prose(20) + "\n\n<tool>\n{\"name\":\"read\"}\n"
    grown = head + "</tool>\n\n工具之后的正文。\n\n第二段。\n\n"

    mr1 = render_message([{"type": "text", "text": head}], ctx, active_index=0, cache=cache)
    mr2 = render_message([{"type": "text", "text": grown}], ctx, active_index=0, cache=cache)
    c_ops, t_ops = diff_message(mr1, mr2)
    assert t_ops.is_empty
    # 已闭合的第一段（含已闭合工具协议）必须落在 diff 的公共前缀里：
    # base == 0 意味着从容器第一个节点开始删 → 上方正文整块重建（用户可见闪烁）。
    assert c_ops.base > 0, f"上方已闭合段被重建：base={c_ops.base} delete={c_ops.delete}"
    stable_keys = [it.key for it in mr2.content if it.key != CHAR_COUNT_KEY][: c_ops.base]
    assert stable_keys, "拆分后应存在稳定前缀段"


def test_split_visible_text_matches_whole_block_render():
    """分段渲染与整块渲染的可见文本必须一致，否则流式结束会「文字变样」。"""
    ctx_stream = RenderCtx(streaming=True, compact=True)
    ctx_done = RenderCtx(streaming=False, compact=True)
    text = (
        _prose(3)
        + "\n\n<tool>\n{\"name\":\"grep\"}\n"
        + "</tool>\n\n工具之后的第一段。\n\n"
        + "第三段正文。\n\n"
    )
    blocks = [{"type": "text", "text": text}]
    split = render_message(blocks, ctx_stream, active_index=0)
    whole = render_message(blocks, ctx_done, active_index=None)
    assert _text(split) == _text(whole)


def test_char_count_is_independent_block():
    ctx = RenderCtx(streaming=True, compact=True)
    mr = render_message([{"type": "text", "text": _prose(40)}], ctx, active_index=-1, char_count=True)
    assert mr.content[-1].key == CHAR_COUNT_KEY
    assert mr.total_blocks == len(mr.content) - 1
    # 内容块 key 不得再带 :cc（带后缀就会在新块出现时被摘除 → 重建）
    assert all(":cc" not in it.key for it in mr.content[:-1])


def test_new_block_does_not_rebuild_previous_prose():
    """新正文块插入时，上一段已定型正文不得被删除重建。"""
    ctx = RenderCtx(streaming=True, compact=True)
    cache = BlockCache()
    head = _prose(20)
    mr1 = render_message(
        [{"type": "text", "text": head}, {"type": "tool_result", "tool_call_id": "c1", "name": "read_file"}],
        ctx,
        active_index=-1,
        char_count=True,
        cache=cache,
    )
    mr2 = render_message(
        [
            {"type": "text", "text": head},
            {"type": "tool_result", "tool_call_id": "c1", "name": "read_file"},
            {"type": "text", "text": _prose(3)},
        ],
        ctx,
        active_index=-1,
        char_count=True,
        cache=cache,
    )
    c_ops, _ = diff_message(mr1, mr2)
    assert c_ops.base > 0, f"上方正文被重建：base={c_ops.base} delete={c_ops.delete}"


def test_inline_groups_kinds_aligned_with_rendered_blocks(monkeypatch):
    """分组排版下渲染块必须与源块一一对应（统计块/拆分段会破坏下标契约）。

    回归：``_perform_update_v2`` 用 ``blocks[i] for i, r in enumerate(mr.content)``
    推导分组 kinds，``layout_items`` 又是 ``zip(strict=True)``。统计块自成一块后
    ``mr.content`` 比 ``blocks`` 多 1，流式首帧即
    ``IndexError: list index out of range``（inline_groups=True 时必崩）。
    """
    from plugins.qt_frontend.contracts.message_layout import ORIGINAL

    from tests.widgets.test_block_render_v2_live import _make_viewer

    blocks = [{"type": "text", "text": _prose(120)}]
    v = _make_viewer(monkeypatch, blocks)
    monkeypatch.setattr(
        type(v),
        "_v2_render_ctx",
        lambda self: RenderCtx(streaming=True, compact=True, inline_groups=True),
    )
    v._output_mode = ORIGINAL
    assert v._perform_update_v2() is True
    assert v._v2_last is not None
    # 分组排版契约：不追加统计块、不拆协议段 → 渲染块数与源块数相等
    assert len(v._v2_last.content) == len(blocks)


def test_code_block_stays_in_live_tail(monkeypatch, qtbot):
    """含未闭合代码块的活动块仍走 live 尾态：上方正文不得整块重建。

    回归：``_v2_live_active`` 原对 compact 模式下的 ``` / ~~~ 一律 return None，
    活动块退回整块渲染，key 含全文指纹 → 每批 ``patchBlocks(base=0, delete=1)``，
    上方已输出正文跟着重绘（用户可见「消息已输出到下面，上面还在刷新」）。
    """
    from tests.widgets.test_block_render_v2_live import _make_viewer

    prose = _prose(60)  # 越过 _LIVE_MIN_CHARS
    blocks = [{"type": "text", "text": prose + "\n\n```python\ndef f(x):\n    return x\n"}]
    v = _make_viewer(monkeypatch, blocks)
    # 桩没有真实窗口构造时的定时器连接。首次 Python 高亮可能异步预热，等首帧落地后再送增量。
    v._render_timer.setSingleShot(True)

    def retry():
        v._perform_update_v2()

    v._render_timer.timeout.connect(retry)
    try:
        assert v._perform_update_v2() is True
        qtbot.waitUntil(lambda: v._v2_last is not None, timeout=5000)
    finally:
        v._render_timer.timeout.disconnect(retry)
    v._page.js_calls.clear()
    v._needs_full_render = False
    blocks[0]["text"] += "\ndef g(y):\n    return y\n"
    assert v._perform_update_v2() is True
    js = "".join(v._page.js_calls)
    # 走 live 通道即可：增量 append 或前缀切片（切片更优，已闭合段直接落 markdown）
    assert "_v2LiveAppend(" in js or "_v2LiveSplit(" in js, "代码块活动块应走 live 增量通道"
    assert "patchBlocks('content-placeholder'" not in js, "上方正文不得被整块替换"
