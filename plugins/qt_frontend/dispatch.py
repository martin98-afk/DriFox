"""把服务的主线程任务交给已有的 Qt 事件循环。"""

from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEventLoop, QObject, Qt, QTimer, pyqtSignal, pyqtSlot

from .dependencies import dispatch


class _OwnerCleanup(QObject):
    """销毁通知由子对象的 Qt 槽接收，避免延迟删除时调用游离的 Python 槽代理。"""

    def __init__(self, owner, callback):
        super().__init__(owner)
        self._callback = callback
        owner.destroyed.connect(self.run)

    def cancel(self) -> bool:
        """撤销未触发的清理。多次通知只能由第一个调用方接管。"""
        return self.__dict__.pop("_callback", None) is not None

    @pyqtSlot()
    def run(self):
        # 循环引用回收时，包装对象的字段可能先于 Qt 的 destroyed 信号清除。
        # 调用前移除引用，回调里再次关窗也不会重复执行。
        callback = self.__dict__.pop("_callback", None)
        if callback is not None:
            callback()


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

    def watch_destroyed(self, owner, callback):
        if not isinstance(owner, QObject):
            owner.destroyed.connect(callback)
        elif not dispatch.is_owner_thread():
            self.post(lambda: self.watch_destroyed(owner, callback))
        elif self.alive(owner):
            _OwnerCleanup(owner, callback)
        else:
            callback()

    def post(self, callback):
        self.posted.emit(callback)

    @pyqtSlot(object)
    def _run(self, callback):
        # singleShot 可能晚于桌面服务卸载，任务本身也可能触发退出。
        if sip.isdeleted(self):
            return
        try:
            callback()
        except Exception:
            from loguru import logger

            logger.exception("主线程任务失败")
        finally:
            if not sip.isdeleted(self):
                self.delivered.emit()

    def schedule(self, delay_ms, callback):
        # 零延迟与普通投递共用队列，避免跨线程时先排队、再设定时器而被后续任务超越。
        if delay_ms == 0:
            self.post(callback)
        elif dispatch.is_owner_thread():
            self._schedule(delay_ms, callback)
        else:
            self.scheduled.emit(delay_ms, callback)

    @pyqtSlot(int, object)
    def _schedule(self, delay_ms, callback):
        QTimer.singleShot(delay_ms, lambda: self._run(callback))

    def wait(self, ready, timeout_ms):
        if ready():
            return True
        loop = QEventLoop()
        self.destroyed.connect(loop.quit)
        timeout = QTimer(loop)
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)

        done = False
        failure = None

        def check():
            nonlocal done, failure
            if done or failure is not None:
                return
            try:
                done = bool(ready())
            except BaseException as exc:
                # 不让异常越过 PyQt 槽边界，退出嵌套事件循环后交还给等待方。
                failure = exc
            if done or failure is not None:
                loop.quit()

        # 原生点击、外部线程和退出请求都能改变条件，未必另有主队列消息。
        probe = QTimer(loop)
        probe.timeout.connect(check)
        self.delivered.connect(check)
        try:
            probe.start(30)
            if timeout_ms is not None:
                timeout.start(max(0, int(timeout_ms)))
            loop.exec()
            if failure is not None:
                raise failure
            return done or (not sip.isdeleted(self) and ready())
        finally:
            timeout.stop()
            probe.stop()
            if not sip.isdeleted(self):
                self.delivered.disconnect(check)
                self.destroyed.disconnect(loop.quit)


class _SettingSubscriptions(QObject):
    """每个视图只连接一个销毁槽，在 Qt 释放子对象之前批量解绑。"""

    def __init__(self, owner):
        super().__init__(owner)
        self.tokens = []
        owner.destroyed.connect(self.clear)

    @pyqtSlot()
    def clear(self):
        for channel, token in self.tokens:
            channel.disconnect(token)
        self.tokens.clear()


def watch_setting(item, callback):
    """显式传递变更源，适配无界面的设置事件。销毁视图时撤销订阅。"""
    from weakref import WeakMethod

    channel = item.valueChanged
    method = WeakMethod(callback)

    def changed(*_):
        slot = method()
        if slot is not None and not sip.isdeleted(slot.__self__):
            slot(item)

    watch_channel(callback.__self__, channel, changed)


def unwatch_setting(owner, item):
    """设置源更换时只移除该对象对旧项的订阅，保留其他窗口和其他设置项。"""
    subscriptions = getattr(owner, "_drifox_setting_subscriptions", None)
    if subscriptions is None:
        return
    channel = item.valueChanged
    for entry in tuple(subscriptions.tokens):
        if entry[0] is channel:
            subscriptions.tokens.remove(entry)
            channel.disconnect(entry[1])


def watch_channel(owner, channel, callback):
    """把事件订阅的有效期绑定到 Qt 对象。"""
    subscriptions = getattr(owner, "_drifox_setting_subscriptions", None)
    if subscriptions is None:
        subscriptions = owner._drifox_setting_subscriptions = _SettingSubscriptions(owner)
    subscriptions.tokens.append((channel, channel.connect(callback)))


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
