"""桌面原生界面工坊。随 UI 插件装卸，旧版主窗口也可独立接收。"""

from __future__ import annotations

import json
from concurrent.futures import Future

from PyQt5 import sip
from PyQt5.QtCore import QObject, QThread, QTimer, pyqtSignal
from PyQt5.QtWidgets import QApplication

from drifox_zero.sdk import pool_for

from .scene import Scene

NAME = "desktop-studio"
SERVICE = "service.desktop-studio:edit"
_controller = None


class Studio(QObject):
    posted = pyqtSignal(object)

    def __init__(self, registry, pool):
        super().__init__()
        self.registry = registry
        self.pool = pool
        self.posted.connect(self.deliver)
        self.scene = self.editor = None
        self.closed = False
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.start)
        if self.pool["plugin.config.read"]("layout_v1", ""):
            self.timer.start(250)

    def start(self):
        if self.closed or QApplication.closingDown():
            return
        try:
            self.ensure()
        except RuntimeError:
            self.timer.start(1200)
        except Exception:
            self.timer.stop()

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
        if self.scene is not None and self.scene.batches:
            self.scene.suspend()()

    def open(self, *_):
        from .editor import Editor

        if self.editor is None or sip.isdeleted(self.editor):
            self.editor = Editor(self, self.ensure())
        self.editor.refresh()
        self.editor.show()
        self.editor.raise_()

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
        if not self.closed and self.scene is not None and self.scene.batches:
            return self.scene.suspend()
        return None

    def dispose(self):
        self.closed = True
        self.timer.stop()
        if self.editor is not None and not sip.isdeleted(self.editor):
            self.editor.close()
            self.editor.deleteLater()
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
    registry.register_ui_module("desktop_customization", lambda: _controller, plugin_name=NAME)
    registry.publish_service(SERVICE, pool, _controller, methods=("submit",))
    registry.register_ui_command("studio", "界面工坊 · 拾取与改造当前窗口", _controller.open, owner=NAME)


def unload_ui(registry):
    global _controller
    if _controller is not None:
        _controller.dispose()
        _controller = None
