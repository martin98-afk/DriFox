"""把服务的主线程任务交给已有的 Qt 事件循环。"""

from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEventLoop, QObject, Qt, QTimer, pyqtSignal, pyqtSlot

from .dependencies import dispatch


class QtDispatcher(QObject):
    posted = pyqtSignal(object)
    scheduled = pyqtSignal(int, object)
    delivered = pyqtSignal()

    def __init__(self, app):
        super().__init__(app)
        self.posted.connect(self._run, Qt.QueuedConnection)
        self.scheduled.connect(self._schedule, Qt.QueuedConnection)

    @staticmethod
    def alive(owner):
        return not isinstance(owner, QObject) or not sip.isdeleted(owner)

    def post(self, callback):
        self.posted.emit(callback)

    @pyqtSlot(object)
    def _run(self, callback):
        try:
            callback()
        except Exception:
            from loguru import logger

            logger.exception("主线程任务失败")
        finally:
            self.delivered.emit()

    def schedule(self, delay_ms, callback):
        if dispatch.is_owner_thread():
            self._schedule(delay_ms, callback)
        else:
            self.scheduled.emit(delay_ms, callback)

    @pyqtSlot(int, object)
    def _schedule(self, delay_ms, callback):
        QTimer.singleShot(delay_ms, lambda: self._run(callback))

    def wait(self, ready, timeout_ms):
        loop = QEventLoop()
        timeout = QTimer(loop)
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)

        def check():
            if ready():
                loop.quit()

        # 原生点击、外部线程和退出请求都能改变条件，未必另有主队列消息。
        probe = QTimer(loop)
        probe.timeout.connect(check)
        self.delivered.connect(check)
        try:
            probe.start(30)
            if timeout_ms is not None:
                timeout.start(max(0, int(timeout_ms)))
            if not ready():
                loop.exec()
            return ready()
        finally:
            timeout.stop()
            probe.stop()
            self.delivered.disconnect(check)


def watch_setting(item, callback):
    """显式传递变更源，适配无界面的设置事件。销毁视图时撤销订阅。"""
    from weakref import WeakMethod

    channel = item.valueChanged
    method = WeakMethod(callback)

    def changed(*_):
        slot = method()
        if slot is not None and not sip.isdeleted(slot.__self__):
            slot(item)

    token = channel.connect(changed)
    callback.__self__.destroyed.connect(lambda: channel.disconnect(token))


def install_dispatcher():
    app = QCoreApplication.instance()
    if app is None:
        raise RuntimeError("Qt 事件循环还未创建")
    if hasattr(app, "_drifox_dispatcher"):
        return
    adapter = QtDispatcher(app)
    detach = dispatch.attach(adapter)
    from .session_events import bind_notifications

    app.destroyed.connect(bind_notifications())
    app.destroyed.connect(detach)
    app._drifox_dispatcher = adapter
