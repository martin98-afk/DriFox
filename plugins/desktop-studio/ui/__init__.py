"""桌面原生界面工坊。随 UI 插件装卸，旧版主窗口也可独立接收。"""

from __future__ import annotations

import json
import logging
from concurrent.futures import Future
from types import SimpleNamespace

from PyQt5 import sip
from PyQt5.QtCore import QObject, QThread, QTimer, pyqtSignal
from PyQt5.QtWidgets import QApplication

from drifox_zero.sdk import pool_for

from .scene import Scene

NAME = "desktop-studio"
SERVICE = "service.desktop-studio:edit"
LAYOUT = "service.desktop-studio:layout"
_controller = None


class Studio(QObject):
    posted = pyqtSignal(object)

    def __init__(self, registry, pool):
        super().__init__()
        self.registry = registry
        self.pool = pool
        self.posted.connect(self.deliver)
        self.scene = None
        self.closed = False
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.start)
        self.layers: list[Scene] = []
        self.timer.start(250)

    def start(self):
        if self.closed or QApplication.closingDown():
            return
        try:
            try:
                self.ensure()
            except RuntimeError:
                self.timer.start(1200)
                return
            # 用户插件可以比桌面更早加载。窗口就绪后再唤醒它们的 inject。
            self.registry.publish_service(LAYOUT, self.pool, self, methods=("mount", "targets"))
        except Exception:
            logging.getLogger(__name__).exception("布局服务启动失败")

    def current(self):
        return self.pool["window.active"]()

    def ensure(self):
        if self.closed:
            raise RuntimeError("界面工坊已关闭")
        if self.scene is not None and not sip.isdeleted(self.scene.desktop):
            return self.scene
        host = self.pool["window.host"]()
        if host is None or self.current() is None:
            raise RuntimeError("请等待桌面完成启动")
        self.scene = Scene(host, self.current, self.registry)
        self.active = self.current()
        host.activeTabChanged.connect(self.follow)
        try:
            raw = self.pool["plugin.config.read"]("layout_v1", "")
            if raw:
                self.scene.resume(json.loads(raw))
        except Exception:
            self.scene.error = "已跳过无法读取的界面方案"
        return self.scene

    def follow(self, *_):
        if self.closed:
            return
        current = self.current()
        if current is self.active:
            return
        self.active = current
        if restore := self.suspend():
            restore()

    def _check_thread(self):
        if self.closed or QThread.currentThread() is not self.thread():
            raise RuntimeError("请在运行中的 Qt 主线程操作界面")

    def targets(self, query="", offset=0):
        self._check_thread()
        return Scene(self.ensure().desktop, self.current, self.registry).inspect(query, offset)

    def mount(self, steps, *, widgets=None):
        """每次注入独占一份可撤销布局，不写入用户手工保存的方案。"""
        self._check_thread()
        scene = self.ensure()
        layer = Scene(scene.desktop, self.current, self.registry)
        for key, factory in (widgets or {}).items():
            if not isinstance(key, str) or not key.isidentifier() or key in layer.factories or not callable(factory):
                raise ValueError("请提供不与内置组件重名的控件工厂")
            layer.factories[key] = factory

        def unmount():
            if layer in self.layers:
                self._check_thread()
                self.layers.remove(layer)
                layer.on_exit = None
                layer.clear()
                layer.back.clear()
                scene.revision += 1

        layer.on_exit = unmount
        layer.apply(steps)
        self.layers.append(layer)
        scene.revision += 1
        return unmount

    def submit(self, window, session, action, **args):
        future = Future()
        self.posted.emit((future, window, session, action, args))
        try:
            return future.result(timeout=5)
        except TimeoutError:
            if future.cancel():
                raise RuntimeError("界面正忙，已取消排队操作") from None
            return future.result()

    def deliver(self, request):
        future, window, session, action, args = request
        if not future.set_running_or_notify_cancel():
            return
        try:
            scene = self.ensure()
            current = self.pool["window.current"]() or {}
            if not window or window != current.get("window_id") or session != (current.get("session_id") or ""):
                raise PermissionError("仅允许当前活动会话操作界面")
            if action == "inspect":
                result = scene.inspect(args.get("query", ""), args.get("offset", 0))
            else:
                revision = args.get("revision")
                if type(revision) is not int or scene.revision != revision:
                    raise ValueError("界面版本已变化，请重新 inspect")
                if action == "apply":
                    scene.apply(args["steps"])
                elif action in {"undo", "redo", "clear"}:
                    getattr(scene, action)()
                elif action == "save":
                    self.save()
                else:
                    raise ValueError("未知操作")
                result = scene.status()
            future.set_result(result)
        except Exception as exc:
            future.set_exception(exc)

    def save(self):
        payload = json.dumps(self.ensure().plan(), ensure_ascii=False, allow_nan=False)
        if not self.pool["plugin.config.write"]("layout_v1", payload):
            raise RuntimeError("界面方案保存失败")

    def suspend(self):
        if self.closed or self.scene is None:
            return None
        pending = [(s, s.suspend()) for s in reversed([self.scene, *self.layers]) if s.batches]
        if not pending:
            return None

        def restore():
            while pending and not self.closed:
                layer, resume = pending.pop()
                if layer is self.scene or layer in self.layers:
                    resume()

        return restore

    def dispose(self):
        self.closed = True
        self.timer.stop()
        while self.layers:
            layer = self.layers.pop()
            layer.on_exit = None
            layer.clear()
        if self.scene is not None and not sip.isdeleted(self.scene.desktop):
            self.scene.desktop.activeTabChanged.disconnect(self.follow)
            self.scene.clear()
        self.deleteLater()


def register_ui(registry):
    global _controller
    app = QApplication.instance()
    if app is None or QThread.currentThread() is not app.thread():
        raise RuntimeError("界面工坊需要 Qt 主线程")
    pool = pool_for(surface="ui")
    _controller = Studio(registry, pool)
    hook = SimpleNamespace(suspend=_controller.suspend)
    registry.register_ui_module("desktop_customization", lambda: hook, plugin_name=NAME)
    registry.publish_service(SERVICE, pool, _controller, methods=("submit",))


def unload_ui(registry):
    global _controller
    if _controller is not None:
        _controller.dispose()
        _controller = None
