"""回合与共享代码的切换边界。不在执行用户代码时持锁。"""

from contextlib import contextmanager
from threading import RLock
from weakref import WeakKeyDictionary

_lock = RLock()
_active = WeakKeyDictionary()
_switching = False
_waiting = []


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
def publication():
    global _switching
    with _lock:
        accepted = not busy()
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
