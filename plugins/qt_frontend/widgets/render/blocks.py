# -*- coding: utf-8 -*-
"""Block 级渲染的数据模型与增量补丁协议。

纯数据 + 纯函数，不构造任何 QWidget，可在任意线程调用。

三件事：

1. ``BlockRender`` 是一条消息渲染后的最小单元，**一个 DOM 节点对应一个实例**。
   这与既有管线「整条消息 → 一整段 HTML → 整页 innerHTML 替换」的根本区别，
   也是「稳定区」不再需要猜测的原因：block 列表本身就是稳定区。
2. ``key`` 是内容指纹，与位置无关。流式期间只有**活动块**的 key 会变，
   历史块全部稳定 → ``diff_renders`` 的前缀匹配直接跳过它们。
3. ``home`` 指定节点归属容器，取代 JS 侧 ``reorganizeContent`` 的事后搬移。

设计文档：docs/superpowers/specs/2026-11-02-block-render-pipeline-design.md
本轮只落地纯函数层，不接任何现有调用点。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Sequence

KIND_TEXT = "text"
KIND_REASONING = "reasoning"
KIND_TOOL = "tool"
KIND_IMAGE = "image"
KIND_CUSTOM = "custom"

# 归属容器：正文区 / 「工具与思考」折叠区
HOME_CONTENT = "content"
HOME_TOOL = "tool"

# 流式字符统计占位块的固定 key（与内容块指纹空间隔离）。
# 独立成块而非折进末块 key：末块一旦从「最后一块」变成「中间块」，key 里的
# :cc 后缀被摘掉 → diff 判定 identity 变化 → 整块删除重建。每次工具/思考/
# 新正文插入都会让上一段已定型正文闪一次（用户可见「上面的内容还在刷新」）。
CHAR_COUNT_KEY = "meta:char-count"

# 流式活动块（纯文本尾态）的固定 key 前缀。
# 活动块在流式期间不走 markdown 全量渲染：节点内维护「已正式化段 + live 纯文本尾」，
# 每批只 append 增量；key 只含块下标（与内容无关）→ identity 恒定 → diff 永远
# 不产生该块的替换 op，DOM 更新由 card_viewers 的增量/正式化通道显式驱动。
LIVE_KEY_PREFIX = "live:"


def live_key(index: int) -> str:
    """活动块的稳定 key（同一位置同一形态跨批次恒等）。"""
    return f"{LIVE_KEY_PREFIX}{index}"


_FINGERPRINT_CHUNK = 128 * 1024


def fingerprint(*parts: Any) -> str:
    """稳定内容指纹（12 位 sha1）。

    用 sha1 而非内置 ``hash()``：后者受 PYTHONHASHSEED 影响，跨进程不稳定，
    会导致同一份历史消息在重启后拿到不同 key（DOM 无法复用、调试时对不上）。
    """
    h = hashlib.sha1()
    for part in parts:
        text = str(part)
        if len(text) <= _FINGERPRINT_CHUNK:
            h.update(text.encode("utf-8", "replace"))
        else:
            # 长正文和思考块分段编码，避免生成与整条消息等长的临时字节串。
            for start in range(0, len(text), _FINGERPRINT_CHUNK):
                h.update(text[start : start + _FINGERPRINT_CHUNK].encode("utf-8", "replace"))
        h.update(b"\x1f")
    return h.hexdigest()[:12]


# 普通 data URI 在 dict 的 repr 中不需要转义。大图分段喂给同一套指纹格式，
# 避免首帧同时构造完整的 repr、UTF-8 副本。特殊字符、嵌套对象仍交给原生 repr。
_LITERAL_ASCII = bytes(c for c in range(32, 127) if c not in b"'\\")


def image_fingerprint(image: dict, compact: bool) -> str:
    """与 fingerprint("image", str(image), compact) 逐字节一致。"""
    if type(image) is not dict or len(image) > 8:
        return fingerprint("image", str(image), compact)
    items = tuple(image.items())
    if not all(type(k) is str and type(v) is str for k, v in items):
        return fingerprint("image", str(image), compact)
    url = next((v for k, v in items if k == "url"), "")
    if len(url) < _FINGERPRINT_CHUNK or not url.isascii():
        return fingerprint("image", str(image), compact)

    h = hashlib.sha1(b"image\x1f{")
    for i, (key, value) in enumerate(items):
        if i:
            h.update(b", ")
        if key != "url":
            h.update(f"{key!r}: {value!r}".encode("utf-8", "replace"))
            continue
        h.update(b"'url': '")
        for start in range(0, len(url), _FINGERPRINT_CHUNK):
            chunk = url[start : start + _FINGERPRINT_CHUNK].encode("ascii")
            if chunk.translate(None, _LITERAL_ASCII):
                return fingerprint("image", str(image), compact)
            h.update(chunk)
        h.update(b"'")
    h.update(b"}\x1f")
    h.update(str(compact).encode("utf-8", "replace"))
    h.update(b"\x1f")
    return h.hexdigest()[:12]


@dataclass(frozen=True)
class RenderCtx:
    """渲染上下文（一次渲染内不可变）。

    ``streaming`` 决定协议段是否可能未闭合；``compact`` 是简洁模式；
    ``lazy_body`` 让折叠态工具块 body 只出空占位；``heavy_caps`` 是历史卡的
    重负载截断上限 (result, diff, echarts)。
    """

    streaming: bool = False
    compact: bool = False
    # 有序展示：保留块的原始顺序，供消息排版策略就地分组。
    inline_groups: bool = False
    lazy_body: bool = False
    heavy_caps: tuple[int, int, int] | None = None
    # 已完成工具的协议段指纹集合：流式期未闭合协议段命中时丢弃，
    # 避免模型照抄协议文本产生的重复占位框（沿用 _inject_tool_blocks 语义）
    tool_fingerprints: frozenset[str] = frozenset()
    pygments_style: str = "dracula"
    icon_prefix: str = ""
    code_font_size: int = 13

    @cached_property
    def tool_signature(self) -> str:
        """同样多的已完成工具可能是不同调用。按需计算，正文块不保留整个集合。"""
        return fingerprint(*sorted(self.tool_fingerprints)) if self.tool_fingerprints else ""


@dataclass(frozen=True)
class BlockRender:
    """一个待落地 DOM 节点的完整描述。

    ``identity`` 是 DOM 复用判据：三个字段全等价才算「同一个节点、无需改动」。
    仅比 key 不比 kind/home 会让「同内容不同归属」的块被误判为未变化。
    """

    kind: str
    key: str
    html: str
    home: str = HOME_CONTENT
    think_count: int = 0

    @property
    def identity(self) -> tuple[str, str, str]:
        return (self.kind, self.home, self.key)


@dataclass(frozen=True)
class PatchOps:
    """容器子节点的 splice 指令：从 ``base`` 起删 ``delete`` 个，插入 ``items``。"""

    base: int
    delete: int
    items: tuple[BlockRender, ...]

    @property
    def is_empty(self) -> bool:
        return self.delete == 0 and not self.items

    def to_payload(self) -> dict:
        """JS 侧 ``patchBlocks`` 的入参形态。"""
        return {
            "base": self.base,
            "delete": self.delete,
            "items": [{"kind": it.kind, "key": it.key, "html": it.html, "home": it.home} for it in self.items],
        }


# 流式批次经常只更新正文，空工具容器无需每拍分配指令。
_EMPTY_PATCH = PatchOps(0, 0, ())


def diff_renders(old: Sequence[BlockRender], new: Sequence[BlockRender]) -> PatchOps:
    """按 identity 计算公共前缀/后缀，返回最小 splice 指令。

    与既有 ``_extract_closed_segments`` 的思路区别：那边在 markdown 字符串里
    找 ``\\n\\n`` 边界并判定 fence / think / tool 是否闭合，任何一处判错就把
    半截内容当完整段产出（P004 / P003 一族的根因）；这边只比 block 指纹，
    闭合判断由 block 列表本身保证，不存在「猜错」这个失效模式。

    流式的典型结果：前缀 = 全部历史块，后缀 = 0，delete = 1，items = 1 个新
    活动块。即每批只替换一个节点的内容。
    """
    old_n = len(old)
    new_n = len(new)
    if not old_n and not new_n:
        return _EMPTY_PATCH
    if old is new:
        return PatchOps(old_n, 0, ())
    limit = min(old_n, new_n)

    # 长回复通常只更新活动末块，后面可能还有统计节点。用元组批量比较共享前缀。
    # 完全相等是 identity 相等的充分条件。遇到差异仍逐块核对，HTML 变化不代表节点变化。
    prefix = 0
    # 限制临时切片大小。超出长回复前缀缓存容量时仍可逐个比较，不额外复制大列表。
    snapshots = limit <= 4096 and type(old) is tuple and type(new) is tuple
    if snapshots and limit >= 32 and old[0] is new[0]:
        stable = limit - 2
        if old[:stable] == new[:stable]:
            prefix = stable
    while prefix < limit:
        left, right = old[prefix], new[prefix]
        if left is not right and left.identity != right.identity:
            break
        prefix += 1

    suffix = 0
    remaining = limit - prefix
    # 中途某一块被修订时，其后的节点也常常整段复用。
    if snapshots and remaining >= 32 and old[-1] is new[-1]:
        stable = remaining - 1
        if old[-stable:] == new[-stable:]:
            suffix = stable
    while suffix < remaining:
        left, right = old[old_n - 1 - suffix], new[new_n - 1 - suffix]
        if left is not right and left.identity != right.identity:
            break
        suffix += 1

    tail = new_n - suffix if suffix else new_n
    return PatchOps(base=prefix, delete=old_n - prefix - suffix, items=tuple(new[prefix:tail]))
