"""不同代的 IM 服务有独立的事件循环，按平台共享尚未结束的断开任务。"""

from concurrent.futures import Future
from threading import Lock

_lock = Lock()
_pending: dict[str, set[Future]] = {}


def track(platform: str, future: Future) -> None:
    def release(done):
        with _lock:
            tasks = _pending[platform]
            tasks.remove(done)
            if not tasks:
                del _pending[platform]

    with _lock:
        _pending.setdefault(platform, set()).add(future)
    # 已完成的 Future 会同步执行回调。
    future.add_done_callback(release)


def pending(platform: str) -> tuple[Future, ...]:
    with _lock:
        return tuple(_pending.get(platform, ()))
