# -*- coding: utf-8 -*-
"""聊天渲染和预览图的有界缓存。纯数据结构不加载 Qt 或 Servo。"""

import sys
from collections import OrderedDict
from collections.abc import MutableMapping

# 工具 Markdown 是从原始消息生成的派生内容。长 diff、图表和多字节字符也按占用计费。
_MAX_TOOL_MD_ENTRIES = 32
_MAX_TOOL_MD_BYTES = 2 * 1024 * 1024


class _BoundedToolMdCache(dict):
    """按 FIFO 释放派生内容，批量写入也须经过 __setitem__ 的预算检查。"""

    # dict 的这些内置方法绕过 __setitem__，改用映射协议实现。
    update = MutableMapping.update
    setdefault = MutableMapping.setdefault

    def __init__(self, *args, **kwargs):
        if args or kwargs:
            self.update(*args, **kwargs)

    def __ior__(self, other):
        self.update(other)
        return self

    def _store(self, key: str, value: str, *, evict: bool) -> None:
        if _MAX_TOOL_MD_ENTRIES <= 0 or (not evict and len(self) >= _MAX_TOOL_MD_ENTRIES):
            return
        size = sys.getsizeof(key) + sys.getsizeof(value)
        # 字符串交给 orjson 后可能多出 UTF-8 缓存，每字符至多再占 4 字节。
        # 按累计写入量保守估算，覆盖和删除都不减。只有可能超预算时才逐项精算，
        # 避免拿删除时已经增长的大小冲减旧账，也兼容热更新前没有计数的实例。
        admitted = size + (getattr(self, "_admitted", _MAX_TOOL_MD_BYTES) if self else 0)
        if admitted * 5 > _MAX_TOOL_MD_BYTES:
            admitted = 0
            for other, text in self.items():
                if other == key:
                    # 更新已有项时 dict 仍保留原键及其 UTF-8 缓存。
                    size = sys.getsizeof(other) + sys.getsizeof(value)
                else:
                    admitted += sys.getsizeof(other) + sys.getsizeof(text)
            if size > _MAX_TOOL_MD_BYTES:
                self.pop(key, None)
                return
            admitted += size
            if not evict and admitted > _MAX_TOOL_MD_BYTES:
                return
        if admitted > _MAX_TOOL_MD_BYTES:
            for oldest in tuple(self):
                if oldest != key:
                    admitted -= sys.getsizeof(oldest) + sys.getsizeof(self.pop(oldest))
                    if admitted <= _MAX_TOOL_MD_BYTES:
                        break
        elif len(self) >= _MAX_TOOL_MD_ENTRIES and key not in self:
            self.pop(next(iter(self)))
        super().__setitem__(key, value)
        self._admitted = admitted

    def __setitem__(self, key, value) -> None:
        self._store(key, value, evict=True)


def remember_tool_markdown(cache: dict, key: str, value: str) -> None:
    """顺序回放只填空位，否则前几条未命中会逐个挤掉后面本可命中的工具。"""
    if isinstance(cache, _BoundedToolMdCache):
        cache._store(key, value, evict=False)
    else:
        cache[key] = value


class _BoundedLRUCache(OrderedDict):
    """读写命中时更新顺序，超限后淘汰最久未使用的项。"""

    def __init__(self, max_entries: int = 32):
        super().__init__()
        self._max_entries = max_entries

    def __setitem__(self, key, value) -> None:
        if self._max_entries <= 0:
            return
        if key in self:
            self.move_to_end(key)
        elif len(self) >= self._max_entries:
            self.popitem(last=False)
        super().__setitem__(key, value)

    def copy(self):
        # OrderedDict.copy 会用默认容量 32 重新插入，丢失较大缓存的早期条目。
        clone = type(self)(self._max_entries)
        clone.update(self)
        return clone

    def get(self, key, default=None):
        if key in self:
            self.move_to_end(key)
        return super().get(key, default)
