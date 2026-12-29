"""按事件类型分发全局守卫，减少每次布局和绘制的 Python 回调。"""

from collections.abc import Callable, Iterable
from weakref import ref

from PyQt5.QtCore import QObject


class _EventGuards(QObject):
    def __init__(self, parent):
        super().__init__(parent)
        self.handlers = {}
        self.observers = {}

    def eventFilter(self, a0, a1):
        if a1 is None:
            return False
        kind = a1.type()
        # 常驻的分栏、绘制监听按 Qt 的后装先调次序执行。弹窗和拖放仍用各自的原生过滤器。
        if observers := self.__dict__.get("observers"):
            for observe in observers.get(kind, ()):
                if observe(a0, a1):
                    return True
        handle = self.handlers.get(kind)
        return handle(a0, a1) if handle is not None else False


def _router(app: QObject) -> _EventGuards:
    router = getattr(app, "_drifox_event_guards", None)
    if router is None:
        router = _EventGuards(app)
        app.__dict__["_drifox_event_guards"] = router
        app.installEventFilter(router)
    return router


def install_event_guard(app: QObject, kind: int, guard: QObject) -> None:
    """每类事件对应一个常驻守卫。各守卫的安装入口和生命周期保持独立。"""
    _router(app).handlers[kind] = guard.eventFilter


def observe_events(app: QObject, kinds: Iterable[int], observer: QObject) -> Callable[[], None]:
    """复用应用级过滤器。弱引用不延长窗口寿命，显式停止与 Qt 析构均可注销。"""
    # 热更新前创建的路由也可能仍在使用。回调只持有订阅表，不保活窗口和路由。
    observers = _router(app).__dict__.setdefault("observers", {})
    target = ref(observer)
    events = frozenset(kinds)
    active = True

    def observe(obj, event):
        guard = target()
        return active and guard is not None and guard.eventFilter(obj, event)

    def remove():
        nonlocal active
        if not active:
            return
        active = False
        for kind in events:
            rest = tuple(handler for handler in observers[kind] if handler is not observe)
            if rest:
                observers[kind] = rest
            else:
                del observers[kind]

    for kind in events:
        observers[kind] = (observe, *observers.get(kind, ()))
    observer.destroyed.connect(remove)
    return remove
