"""显式管理可重建实例。调用方长期持有 LiveObject，只在使用时读取 current。"""

from __future__ import annotations

import json
from threading import RLock
from weakref import WeakSet

from . import turns

_lock = RLock()
_handles = WeakSet()


class LiveObject[T]:
    __slots__ = ("_value", "__weakref__")

    def __init__(self, value: T):
        if type(vars(type(value)).get("LIVE_SCHEMA")) is not int:
            raise TypeError("可迁移类必须声明整数 LIVE_SCHEMA")
        self._value = value
        with _lock:
            _handles.add(self)

    @property
    def current(self) -> T:
        with _lock:
            return turns.resolve(self, self._value)


def _swap(items, index):
    with _lock:
        for item in items:
            item[0]._value = item[index]


def _close(value):
    close = getattr(value, "close_live", None)
    if close is not None:
        close()


def rebuild(previous, candidate, undo):
    """JSON 复制切断嵌套引用。整组恢复通过后切换，失败仅释放已构建的候选。"""
    version = vars(previous).get("LIVE_SCHEMA")
    target = vars(candidate).get("LIVE_SCHEMA")
    if type(version) is not int or type(target) is not int or target == version:
        raise ValueError("迁移必须更新 LIVE_SCHEMA")
    with _lock:
        handles = [item for item in _handles if type(item._value) is previous]
    items = []
    for handle in handles:
        old = handle._value
        state = json.loads(json.dumps(old.dump_live(), allow_nan=False))
        new = candidate.restore_live(version, state)
        if type(new) is not candidate:
            raise TypeError("restore_live 必须返回候选类的实例")
        undo.callback(_close, new)
        turns.remember(handle, old, undo=undo)
        undo.after_commit(turns.retire_when_unused, handle, lambda obj, old=old: obj is old, _close, old)
        items.append((handle, old, new))
    undo.callback(_swap, items, 1)
    _swap(items, 2)
