"""回合与共享代码的切换边界。不在执行用户代码时持锁。"""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from threading import RLock
from weakref import WeakKeyDictionary, WeakSet

_lock = RLock()
_active = WeakKeyDictionary()
_switching = False
_waiting = []
_current = ContextVar("drifox_session_version", default=None)
_sessions = WeakSet()


class Version:
    """只持有本会话开始后被替换的定义。运行时和最后一个执行分支释放后即可回收。"""

    __slots__ = ("_previous", "__weakref__")

    def __init__(self):
        self._previous = {}
        with _lock:
            _sessions.add(self)

    def run(self, fn, /, *args, **kwargs):
        return run_as(self, fn, *args, **kwargs)


def run_as(version, fn, /, *args, **kwargs):
    """允许显式进入尚未绑定的会话，防止嵌套回调继承上一个会话。"""
    if _current.get() is version:
        return fn(*args, **kwargs)
    with _current.set(version):
        return fn(*args, **kwargs)


def begin_dispatch():
    # 切换中的首次请求由 defer_start 在事务结束后绑定，避免读到半份旧表。
    with _lock:
        return None if _switching else Version()


def current():
    return _current.get()


def resolve(key, latest):
    version = _current.get()
    return latest if version is None else version._previous.get(key, latest)


def remember(key, previous, *, undo=None):
    """写时保留同一份旧值。回滚只撤掉本批登记，不能移除更早的版本。"""
    with _lock:
        for version in list(_sessions):
            if key not in version._previous:
                version._previous[key] = previous
                if undo is not None:
                    undo.callback(version._previous.pop, key, None)


def advance(previous, current, action):
    """版本键使用注册项身份。卸载后即使同名重装也不会重新获得旧实现。"""
    if previous is current or not _sessions:
        return
    with _lock:
        for version in list(_sessions):
            version._previous[current] = version._previous.pop(previous, action)


def route(key, action):
    """版本选择发生在实际调用时，仍由能力池在外层逐次检查授权。"""
    from inspect import iscoroutinefunction

    if iscoroutinefunction(action):

        @wraps(action)
        async def invoke_async(*args, **kwargs):
            return await resolve(key, action)(*args, **kwargs)

        return invoke_async

    @wraps(action)
    def invoke(*args, **kwargs):
        return resolve(key, action)(*args, **kwargs)

    return invoke


def retire_when_unused(key, matches, callback, *args):
    """资源由仍引用它的会话共同保留，最后一个快照消失时只释放一次。"""
    if not _sessions:
        callback(*args)
        return
    from weakref import finalize

    class Lease:
        pass

    lease = Lease()
    with _lock:
        for version in list(_sessions):
            previous = version._previous.get(key)
            if previous is not None and matches(previous):
                version._previous[object()] = lease
    finalize(lease, callback, *args).atexit = False


def invalidate(key):
    """停用和撤权立即生效，不得借历史版本恢复已卸载插件。"""
    with _lock:
        for version in list(_sessions):
            version._previous.pop(key, None)


def has_sessions():
    return bool(_sessions)


def reader(method):
    @wraps(method)
    def read(self, *args, **kwargs):
        # 注册表热读大多只取一项或整表，避免重复打包位置参数和空关键字字典。
        target = resolve(self, self)
        if not kwargs:
            if not args:
                return method(target)
            if len(args) == 1:
                return method(target, args[0])
        return method(target, *args, **kwargs)

    return read


def snapshots(key):
    """只读出旧表，调用方在自身的注册表锁下按来源撤销，避免其它插件提前换代。"""
    if not _sessions:
        return ()
    with _lock:
        copies = {}
        for version in list(_sessions):
            if (value := version._previous.get(key)) is not None:
                copies[id(value)] = value
        return tuple(copies.values())


def preserve_registry(registry, fields):
    if not _sessions:
        return
    from copy import copy

    with _lock:
        readers = [version for version in list(_sessions) if registry not in version._previous]
        if not readers:
            return
        snapshot = copy(registry)
        for key in fields:
            setattr(snapshot, key, copy(getattr(registry, key)))
        for version in readers:
            version._previous[registry] = snapshot
        return snapshot


def pin(owner, key):
    with _lock:
        _active.setdefault(owner, set()).add(key)


def release(owner, key):
    with _lock:
        keys = _active.get(owner)
        if keys:
            keys.discard(key)
            if not keys:
                del _active[owner]


def active():
    with _lock:
        return bool(_active)


def versioned_owners():
    # 兼容仅提供 pin/release 的外部调用方，不能假设其线程已经携带会话版本。
    with _lock:
        return all(callable(getattr(owner, "session_version", None)) for owner in list(_active))


def busy():
    with _lock:
        return bool(_active) or _switching


def defer_start(callback, *args):
    """恰在切换过程中派发的请求等到提交或回滚后，再由会话服务复核请求 ID。"""
    with _lock:
        if not _switching:
            return False
        _waiting.append((callback, args))
        return True


@contextmanager
def publication(*, concurrent=False):
    global _switching
    with _lock:
        accepted = not _switching and (concurrent or not _active)
        if accepted:
            _switching = True
    try:
        yield accepted
    finally:
        if accepted:
            with _lock:
                _switching = False
                queue = _waiting[:]
                _waiting.clear()
            for callback, args in queue:
                callback(*args)
