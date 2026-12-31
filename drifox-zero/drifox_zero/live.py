"""显式管理可重建实例。调用方长期持有 LiveObject，只在使用时读取 current。"""

from __future__ import annotations

import json
from threading import RLock
from weakref import WeakSet

from . import turns

_lock = RLock()
_handles = WeakSet()


class LiveObject[T]:
    __slots__ = ("_value", "_gate", "_migrating", "__weakref__")

    def __init__(self, value: T, *, shared: bool = False):
        if type(vars(type(value)).get("LIVE_SCHEMA")) is not int:
            raise TypeError("可迁移类必须声明整数 LIVE_SCHEMA")
        self._value = value
        self._gate = RLock() if shared else None
        self._migrating = False
        with _lock:
            _handles.add(self)

    @property
    def current(self) -> T:
        if self._gate is not None:
            raise RuntimeError("共享对象必须通过 invoke 访问，不能缓存内部实例")
        with _lock:
            return turns.resolve(self, self._value)

    def invoke(self, method: str, /, *args, **kwargs):
        """共享写入只有一个所有者。方法应为短同步操作，结果不得引用内部可变状态。"""
        if self._gate is None:
            return getattr(self.current, method)(*args, **kwargs)
        with self._gate:
            if self._migrating:
                raise RuntimeError("迁移期间不可重入共享对象")
            return turns.run_as(None, getattr(self._value, method), *args, **kwargs)

    def _release_gate(self):
        self._migrating = False
        assert self._gate is not None
        self._gate.release()


def _swap(items, index):
    with _lock:
        for item in items:
            item[0]._value = item[index]


def _close(value):
    close = getattr(value, "close_live", None)
    if close is not None:
        close()


def _hold(handles, undo):
    # 拒绝等待正在写入的对象。全部持有后才开始导出，直到提交或回滚才允许后续写入。
    for handle in handles:
        if handle._gate is not None:
            # RLock 允许同线程重入。写入回调中触发的更新也必须等待下一次发布。
            if handle._gate.locked() or not handle._gate.acquire(blocking=False):
                raise RuntimeError("共享对象正在写入，保留原版本")
            handle._migrating = True
            undo.callback(handle._release_gate)


def hold_instances(changes, undo):
    """先隔离存量写入，再改动原有函数对象。"""
    owners = {c.owner for c in changes if isinstance(c.owner, type)}
    if not owners:
        return ()
    with _lock:
        handles = [h for h in _handles if owners.intersection(type(h._value).__mro__)]
    _hold(handles, undo)
    return handles


def migrate_instances(handles, changes, undo):
    """同一类型的原地更新。只处理受管对象，不扫描解释器或重跑构造器。"""
    from .live_instances import MigrationError, check_fields, count, instance_plan, seed_fields

    plans = {}
    for handle in handles:
        instance = handle._value
        cls = type(instance)
        if cls not in plans:
            relevant = tuple(c for c in changes if c.owner in cls.__mro__)
            defaults, _, required = instance_plan(relevant)
            plans[cls] = relevant, defaults, required
        seed_fields(instance, plans[cls][1], undo)
    for handle in handles:
        instance = handle._value
        relevant, _, required = plans[type(instance)]
        migrate = getattr(instance, "migrate_live", None)
        if migrate is not None and migrate(changes=relevant, undo=undo) is not True:
            raise MigrationError(relevant[0], "migration_rejected")
        check_fields(instance, required)
        validate = getattr(instance, "validate_live", None)
        if validate is not None and validate() is not True:
            raise MigrationError(relevant[0], "validation_failed")
        count(undo, "instances_checked")
        if handle._gate is not None:
            undo.after_commit(handle._release_gate)


def rebuild(previous, candidate, undo):
    """JSON 复制切断嵌套引用。整组恢复通过后切换，失败仅释放已构建的候选。"""
    version = vars(previous).get("LIVE_SCHEMA")
    target = vars(candidate).get("LIVE_SCHEMA")
    if type(version) is not int or type(target) is not int or target == version:
        raise ValueError("迁移必须更新 LIVE_SCHEMA")
    with _lock:
        handles = [item for item in _handles if type(item._value) is previous]
    items = []
    _hold(handles, undo)
    for handle in handles:
        old = handle._value
        state = json.loads(json.dumps(old.dump_live(), allow_nan=False))
        new = candidate.restore_live(version, state)
        if type(new) is not candidate:
            raise TypeError("restore_live 必须返回候选类的实例")
        undo.callback(_close, new)
        validate = getattr(new, "validate_live", None)
        if validate is not None and validate() is not True:
            raise ValueError("迁移后状态校验失败")
        if handle._gate is None:
            turns.remember(handle, old, undo=undo)
            undo.after_commit(turns.retire_when_unused, handle, lambda obj, old=old: obj is old, _close, old)
        else:
            undo.after_commit(_close, old)
        items.append((handle, old, new))
    undo.callback(_swap, items, 1)
    _swap(items, 2)
    if items:
        from .live_instances import count

        count(undo, "instances_rebuilt", len(items))
    for handle in handles:
        if handle._gate is not None:
            undo.after_commit(handle._release_gate)
