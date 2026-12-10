# -*- coding: utf-8 -*-
"""消息级渲染：block 列表 → BlockRender 列表 + 容器划分 + 增量补丁。

与既有管线的输出对照：

| 既有 | 本模块 |
|---|---|
| ``content_to_markdown(blocks)`` 拼整串 | 不拼串，逐 block 渲染 |
| 8 道预处理扫整串 | 每道只扫单个 text block |
| ``md.convert`` 一次出整页 HTML | 每 block 一次 convert |
| ``updateContent`` 整页 innerHTML 替换 | ``patchBlocks`` 定点 splice |
| ``reorganizeContent`` 事后搬移节点 | 渲染时按 ``home`` 直接分容器 |

``render_message`` 是纯函数：同样的 blocks + ctx 任何线程都得到同样结果，
因此可以整体挪进线程池，也可以在测试里逐字比对产物。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Sequence

from app.widgets.render.block_render import CHAR_COUNT_HTML, render_blocks
from app.widgets.render.blocks import (
    CHAR_COUNT_KEY,
    HOME_CONTENT,
    HOME_TOOL,
    KIND_TEXT,
    BlockRender,
    PatchOps,
    RenderCtx,
    diff_renders,
)


@dataclass(frozen=True)
class MessageRender:
    """一条消息的完整渲染结果，按归属容器分组。"""

    content: tuple[BlockRender, ...]
    tool: tuple[BlockRender, ...]

    @property
    def total_blocks(self) -> int:
        return sum(1 for it in (*self.content, *self.tool) if it.key != CHAR_COUNT_KEY)


def active_block_index(blocks: Sequence[Dict[str, Any]], streaming: bool) -> int | None:
    """流式期间仍在增长的活动块下标（最后一个 text / reasoning 块）。

    只认 text / reasoning：工具结果一旦到达即定型（结构由 tool_call_id 决定，
    内容不再追加）。工具的「运行中 → 完成」是**另一个 block**（tool_streaming
    由 JS 注入，不在 block 列表里），因此不在此列。
    """
    if not streaming:
        return None
    for idx in range(len(blocks) - 1, -1, -1):
        blk = blocks[idx]
        if isinstance(blk, dict) and blk.get("type") in ("text", "reasoning"):
            return idx
    return None


def render_message(
    blocks: Sequence[Dict[str, Any]],
    ctx: RenderCtx,
    *,
    active_index: int | None = None,
    char_count: bool = False,
    cache=None,
    live_index: int | None = None,
    live_html: str = "",
    previous: MessageRender | None = None,
) -> MessageRender:
    """渲染一条消息。

    Args:
        blocks: 标准内容块列表。
        ctx: 渲染上下文。
        active_index: 仍在增长的块下标；None 时按 ``ctx.streaming`` 自动推断。
        char_count: 是否追加字符统计块。独立成块（key = ``CHAR_COUNT_KEY``）、
            位置固定在正文末尾，不参与内容块指纹（否则新块插入时旧末块的
            ``:cc`` 后缀被摘除，会整块删除重建）。
        cache: 可选的 ``BlockCache``（按 viewer 独享）。
        live_index: 流式纯文本尾态的活动块下标（见 ``render_blocks``）。
        live_html: 活动块首帧纯文本 HTML。
        previous: 同一视图、相同渲染设置的上一批快照。整体替换内容或主题时传 None。
    """
    if live_index is None and active_index is None and ctx.streaming:
        active_index = active_block_index(blocks, True)

    # 两个独立容器的旧布局不保留原始下标；原始模式及插件分组的正文序列才可逐位比对。
    prior = previous.content if previous is not None and (ctx.inline_groups or not ctx.compact) else ()
    rendered = render_blocks(
        blocks, ctx, active_index, cache, live_index=live_index, live_html=live_html, previous=prior
    )
    # 有序布局只更改物理容器，home 仍用于辨识应保留在正文的编辑工具。
    content = rendered if ctx.inline_groups else [it for it in rendered if it.home == HOME_CONTENT]
    tool = [] if ctx.inline_groups else [it for it in rendered if it.home == HOME_TOOL]

    if char_count and content and not ctx.inline_groups:
        # 统计节点独立成块：位置固定在容器末尾，key 与内容无关。
        # 内容块 key 因此完全不受「自己是不是末块」影响，新块插入时上方
        # 已定型块 identity 不变、不产生 patch。
        # inline_groups 下不追加：分组排版按渲染块下标回查源块元数据，
        # 多一个无源块会让下标错位/越界（统计节点本身是空占位，无视觉损失）。
        content = [
            *content,
            BlockRender(kind=KIND_TEXT, key=CHAR_COUNT_KEY, html=CHAR_COUNT_HTML, home=HOME_CONTENT),
        ]
    return MessageRender(content=tuple(content), tool=tuple(tool))


def diff_message(old: MessageRender | None, new: MessageRender) -> tuple[PatchOps, PatchOps]:
    """返回 (正文容器补丁, 工具容器补丁)。"""
    if old is None:
        empty: tuple[BlockRender, ...] = ()
        return diff_renders(empty, new.content), diff_renders(empty, new.tool)
    return diff_renders(old.content, new.content), diff_renders(old.tool, new.tool)


def visible_text(html: str) -> str:
    """粗略取 HTML 可见文本（测试对比用，不追求完整 HTML 语义）。

    目的只是让「新旧管线产物是否等价」有个可断言的口径：去掉标签、压缩空白后
    比较纯文本。样式属性差异、属性顺序差异不影响判定。
    """
    import re

    text = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", html, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    from html import unescape

    text = unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def collect_texts(renders: Sequence[BlockRender]) -> List[str]:
    return [visible_text(it.html) for it in renders if it.html.strip()]
