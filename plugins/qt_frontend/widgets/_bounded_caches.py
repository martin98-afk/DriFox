# -*- coding: utf-8 -*-
"""有界缓存放置点：被多个 viewer（webview / qt 渲染通道）共享的无界缓存治理件。

放独立模块的原因：card_viewers.py 顶部拉 QWebEngineWidgets，而 qt 渲染通道
（markdown_block_viewer）的存在意义就是脱离 WebEngine 依赖——若从 card_viewers
import 本类会把 WebEngine DLL 链拉进 Qt 通道，故此处只放无依赖的纯数据结构。
"""

import sys
from collections import OrderedDict

# 工具 Markdown 是从原始消息生成的派生内容。长 diff、图表和多字节字符也按占用计费。
_MAX_TOOL_MD_ENTRIES = 32
_MAX_TOOL_MD_BYTES = 2 * 1024 * 1024


class _BoundedToolMdCache(dict):
    """新完成的工具优先入缓存，淘汰只影响下次构建 Markdown 的命中率。"""

    def _store(self, key: str, value: str, *, evict: bool) -> None:
        if not evict and len(self) >= _MAX_TOOL_MD_ENTRIES:
            return
        size = sys.getsizeof(key) + sys.getsizeof(value)
        if size > _MAX_TOOL_MD_BYTES:
            self.pop(key, None)
            return
        # 最多 32 项。只在写入时核算，兼容插件重载和调用方直接 pop、clear。
        remaining = _MAX_TOOL_MD_BYTES - size
        for other, text in self.items():
            if other != key:
                remaining -= sys.getsizeof(other) + sys.getsizeof(text)
        if not evict and remaining < 0:
            return
        if remaining < 0 or (key not in self and len(self) >= _MAX_TOOL_MD_ENTRIES):
            for oldest in tuple(self):
                if oldest == key:
                    continue
                remaining += sys.getsizeof(oldest) + sys.getsizeof(self.pop(oldest))
                if remaining >= 0:
                    break
        super().__setitem__(key, value)

    def __setitem__(self, key, value) -> None:
        self._store(key, value, evict=True)


def remember_tool_markdown(cache: dict, key: str, value: str) -> None:
    """顺序回放只填空位，否则前几条未命中会逐个挤掉后面本可命中的工具。"""
    if isinstance(cache, _BoundedToolMdCache):
        cache._store(key, value, evict=False)
    else:
        cache[key] = value


class _BoundedLRUCache(OrderedDict):
    """[A3-2] 有界 LRU 缓存：写入超上限淘汰最旧（最久未触碰），命中触碰热序。

    用于缩略图一类「键=路径、值=QPixmap」的存活期内只增缓存（读侧同文件
    可触碰热序，与 _BoundedToolMdCache 的 FIFO 不同）。
    """

    def __init__(self, max_entries: int = 32):
        super().__init__()
        self._max_entries = max_entries

    def __setitem__(self, key, value) -> None:
        if key in self:
            self.move_to_end(key)
        elif len(self) >= self._max_entries:
            self.popitem(last=False)
        super().__setitem__(key, value)

    def get(self, key, default=None):
        if key in self:
            self.move_to_end(key)
        return super().get(key, default)
