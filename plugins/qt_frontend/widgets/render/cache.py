# -*- coding: utf-8 -*-
"""块级渲染缓存：已定型块的 HTML 不再重算。

为什么需要它
------------
``render_blocks`` 每次都对全部 block 跑一遍渲染。流式期间每批只改动活动块，
但历史块（工具结果、思考块、已完成的正文段）会被反复重算 —— 这就是既有管线
「每批重扫整条消息」的 O(n²) 成本来源，换成 block 切分只是把它变成「每批重渲
全部块」，量级没变。

缓存按 ``BlockRender.key`` 索引：key 是内容指纹，内容不变则 key 不变，直接命中。
活动块的 key 带 completed 维度，且文本长度每批都变 → 天然不命中，无需额外失效。

线程安全：缓存挂在调用方传入的实例上（每个 viewer 一个），不跨 viewer 共享，
避免不同渲染参数（compact / lazy_body / 主题）互相污染。
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from sys import getsizeof
from typing import Dict

from .blocks import KIND_CUSTOM, KIND_TEXT, BlockRender

# 每卡 HTML 的 LRU 上限。超出容量的普通正文还可以核对上一批已挂载的块。
_MAX_ENTRIES = 1024
# 流式编辑可能不断替换已完成的块。按新增 HTML 的实际存储量决定何时清退旧版本。
_SWEEP_BYTES = 512 * 1024


@dataclass(frozen=True, slots=True)
class SegmentPrefix:
    """单个活动块上次确认的不可合并前缀。只记 LRU 键，不延长渲染对象寿命。"""

    text: str
    compact: bool
    tags: tuple[str, ...]
    offset: int
    keys: tuple[str, ...]
    next_offset: int


class BlockCache:
    """按内容指纹缓存 BlockRender（LRU）。"""

    # 类默认值也覆盖热更新前已创建的缓存。
    prefix: SegmentPrefix | None = None
    _written_bytes = 0
    _large_positions: tuple[tuple[int, int], ...] = ()
    _recent: tuple[tuple[str, ...], tuple[BlockRender, ...]] | None = None

    def __init__(self, max_entries: int = _MAX_ENTRIES) -> None:
        self._items: "OrderedDict[str, BlockRender]" = OrderedDict()
        self._max = max_entries
        self.hits = 0
        self.misses = 0

    def get(self, key: str, *, expected_key: str | None = None) -> BlockRender | None:
        """同一个工具调用可替换旧版本，只有渲染指纹一致才能复用。"""
        item = self._items.get(key)
        if item is None or (expected_key is not None and item.key != expected_key):
            self.misses += 1
            return None
        self._recent = None
        self._items.move_to_end(key)
        self.hits += 1
        return item

    def resume(self, prefix: SegmentPrefix, previous: Sequence[BlockRender], first: int) -> list[BlockRender]:
        """完整命中才前移 LRU，已淘汰的普通正文可按位置核对上一批快照。"""
        # 上一批已按顺序命中过同一组键，且 LRU 未变。调用方会追加活动段，必须返回独立列表。
        recent = self._recent
        if recent is not None and recent[0] is prefix.keys:
            self.hits += len(recent[1])
            return list(recent[1])
        try:
            items = [self._items[key] for key in prefix.keys]
        except KeyError:
            end = first + len(prefix.keys)
            if end > len(previous) or prefix.next_offset or "<" in prefix.text:
                return []
            prior = previous[first:end]
            if any(item.kind != KIND_TEXT or item.key != key for item, key in zip(prior, prefix.keys, strict=True)):
                return []
            return list(prior)
        for key in prefix.keys:
            self._items.move_to_end(key)
        self._recent = (prefix.keys, tuple(items))
        self.hits += len(items)
        return items

    def put(self, key: str, value: BlockRender) -> None:
        self._recent = None
        self._written_bytes += getsizeof(value.html)
        self._items[key] = value
        self._items.move_to_end(key)
        while len(self._items) > self._max:
            self._items.popitem(last=False)

    def trim_stream(self, rendered: Sequence[BlockRender]) -> None:
        """只淘汰已经退出画面的版本，长正文、工具和插件块仍能原样复用。"""
        if self._written_bytes < _SWEEP_BYTES and rendered:
            # 大块刚触发过清理，随后可能被几个字替换。只核对其位置，无需逐帧重扫全文。
            large = self._large_positions
            if not large or all(i < len(rendered) and id(rendered[i]) == ident for ident, i in large):
                return
        self.retain_rendered(rendered)
        big = {id(item) for item in self._items.values() if getsizeof(item.html) >= _SWEEP_BYTES}
        if big:
            # 重复段落只记录一个位置。仅存整数，不延长淘汰块的生命期。
            positions = {id(item): i for i, item in enumerate(rendered) if id(item) in big}
            self._large_positions = tuple(positions.items())

    def retain_rendered(self, rendered: Sequence[BlockRender]) -> None:
        """只保留本次仍在用的块。流式分段、编辑前的 HTML 无需随整张卡常驻。"""
        self._written_bytes = 0
        self._large_positions = ()
        self._recent = None
        if not self._items or (
            len(self._items) == len(rendered) == 1 and next(iter(self._items.values())) is rendered[0]
        ):
            return
        # 重复段落可共享一项，已挂载块也可能跳过 LRU。按对象匹配，临时集合以缓存容量为限。
        stale = set(map(id, self._items.values()))
        stale.difference_update(map(id, rendered))
        if not stale:
            return
        for key in [key for key, item in self._items.items() if id(item) in stale]:
            del self._items[key]

    def invalidate_custom(self) -> None:
        self._recent = None
        # 自定义块的指纹只包含数据，不含渲染器版本。其余正文、工具等继续复用。
        for key in [key for key, item in self._items.items() if item.kind == KIND_CUSTOM]:
            del self._items[key]

    def clear_prefix(self) -> None:
        self.prefix = None
        self._recent = None

    def clear(self) -> None:
        self.clear_prefix()
        self._written_bytes = 0
        self._large_positions = ()
        self._items.clear()
        self.hits = 0
        self.misses = 0

    def __len__(self) -> int:
        return len(self._items)

    @property
    def capacity(self) -> int:
        return self._max

    @property
    def stats(self) -> Dict[str, int]:
        return {"size": len(self._items), "hits": self.hits, "misses": self.misses}
