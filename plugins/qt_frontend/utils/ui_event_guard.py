"""按事件类型分发全局守卫，减少每次布局和绘制的 Python 回调。"""

from PyQt5.QtCore import QObject


class _EventGuards(QObject):
    def __init__(self, parent):
        super().__init__(parent)
        self.handlers = {}

    def eventFilter(self, a0, a1):
        if a1 is None:
            return False
        handle = self.handlers.get(a1.type())
        return handle(a0, a1) if handle is not None else False


def install_event_guard(app: QObject, kind: int, guard: QObject) -> None:
    """每类事件对应一个常驻守卫。各守卫的安装入口和生命周期保持独立。"""
    router = getattr(app, "_drifox_event_guards", None)
    if router is None:
        router = _EventGuards(app)
        app.__dict__["_drifox_event_guards"] = router
        app.installEventFilter(router)
    router.handlers[kind] = guard.eventFilter
