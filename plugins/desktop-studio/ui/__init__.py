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

    @staticmethod
    def _caller_plugin() -> str:
        """当前正在调用布局服务的插件名；取不到时为空串。"""
        try:
            from drifox_zero.sdk import service_caller

            return str(service_caller() or "")
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _mount_steps(steps) -> list:
        """从布局步骤提取可展示的位置摘要（只收 add 步骤的 target/place/id）。"""
        places, seen = [], set()
        for step in steps or ():
            if not isinstance(step, dict) or step.get("op") != "add":
                continue
            target = str(step.get("target") or "").strip().lower() or "desktop"
            mode = str(step.get("place") or "").strip().lower() or "inside"
            key = (target, mode)
            if key in seen:
                continue
            seen.add(key)
            places.append({"target": target, "place": mode, "title": str(step.get("id") or "")})
        return places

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
        self._leases = {}
        self.last_fault = ""
        self._mount_seq = 0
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
            self.registry.publish_service(LAYOUT, self.pool, self, methods=("mount", "stage", "targets", "health"))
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
        if self.scene is not None:
            self.scene.advance_revision()
        if restore := self.suspend():
            restore()

    def _check_thread(self):
        if self.closed or QThread.currentThread() is not self.thread():
            raise RuntimeError("请在运行中的 Qt 主线程操作界面")

    def targets(self, query="", offset=0):
        self._check_thread()
        return Scene(self.ensure().desktop, self.current, self.registry).inspect(query, offset)

    def health(self):
        self._check_thread()
        return {"mounted": len(self.layers), "last_failure": self.last_fault}

    def _withdraw_fault(self, layer, reason):
        if self.closed or layer not in self.layers or layer.on_exit is None:
            return
        self.last_fault = reason
        logging.getLogger(__name__).error("自动撤回异常视图 %s", reason)
        layer.on_exit()

    def fault(self, widget, reason):
        """Qt 回调异常只归因到出错控件所属的布局。移出当前绘制/信号调用栈后撤回。"""
        if self.closed or QThread.currentThread() is not self.thread():
            return
        from PyQt5.QtWidgets import QWidget

        if not isinstance(widget, QWidget) or sip.isdeleted(widget):
            return
        for layer in tuple(self.layers):
            for key, root in layer.owned.items():
                if not sip.isdeleted(root) and (widget is root or root.isAncestorOf(widget)):

                    def withdraw():
                        if layer.owned.get(key) is root:
                            self._withdraw_fault(layer, reason)

                    QTimer.singleShot(0, withdraw)
                    return

    def mount(self, steps, *, widgets=None, health=None, validate=False):
        """每次注入独占一份可撤销布局，不写入用户手工保存的方案。"""
        self._check_thread()
        scene = self.ensure()
        owner = self._caller_plugin()
        layer = Scene(scene.desktop, self.current, self.registry)
        self._mount_seq += 1
        mount_id = f"{id(layer)}:{self._mount_seq}"
        for key, factory in (widgets or {}).items():
            if not isinstance(key, str) or not key.isidentifier() or key in layer.factories or not callable(factory):
                raise ValueError("请提供不与内置组件重名的控件工厂")
            layer.factories[key] = factory

        if health is not None and not callable(health):
            raise ValueError("health 需要无参数的同步检查函数")
        timer = QTimer(self)
        timer.setInterval(500)

        def observe():
            if self.closed or layer not in self.layers or not layer.batches:
                return
            try:
                if any(sip.isdeleted(w) for w in layer.owned.values()):
                    self._withdraw_fault(layer, "组件已提前销毁")
                elif health is not None and health() is not True:
                    self._withdraw_fault(layer, "健康检查未通过")
            except Exception as exc:
                self._withdraw_fault(layer, type(exc).__name__)

        def unmount():
            if layer in self.layers:
                self._check_thread()
                timer.stop()
                timer.deleteLater()
                self.layers.remove(layer)
                self._leases.pop(unmount, None)
                layer.on_exit = None
                try:
                    layer.clear()
                finally:
                    try:
                        layer.discard_parked()
                        layer.back.clear()
                        scene.advance_revision()
                    finally:
                        try:
                            self.registry.remove_layout_mount(mount_id)
                        except Exception:  # noqa: BLE001
                            pass

        layer.on_exit = unmount
        try:
            layer.apply(steps)
            if validate and health is not None:
                from inspect import iscoroutine, isgenerator

                result = health()
                if iscoroutine(result) or isgenerator(result):
                    result.close()
                if result is not True:
                    raise RuntimeError("候选布局健康检查未通过")
        except BaseException:
            try:
                layer.clear()
            finally:
                timer.deleteLater()
            raise
        self.layers.append(layer)
        self._leases[unmount] = layer
        if health is not None or layer.exit_key is not None:
            timer.timeout.connect(observe)
            timer.start()
        scene.advance_revision()
        try:
            layer._mount_id = mount_id
        except Exception:  # noqa: BLE001
            pass
        summary = self._mount_steps(steps)
        if owner and summary:
            try:
                self.registry.note_layout_mount(mount_id, owner, summary)
            except Exception:  # noqa: BLE001
                pass
        return unmount

    def stage(self, token, previous, steps, *, widgets=None, health=None):
        """宿主内部试载；不向插件开放一个可遗漏提交/回滚的半成品事务。"""
        self._check_thread()
        if not self.registry.accepts_layout_token(token):
            raise PermissionError("仅允许 UI 试载入口准备事务布局")
        restore = None
        layer = self._leases.get(previous)
        if layer is not None:
            try:
                restore = layer.park()
            except BaseException:
                # 旧组件已损坏而无法归还时必须撤回，不保留半套不可用布局。
                previous()
                raise

        def resume():
            # 试载间若已明确卸载/撤权，不能把已退役的上一代重新挂回。
            if restore is not None and layer in self.layers and layer._parked is not None:
                try:
                    restore()
                except BaseException:
                    previous()
                    raise

        try:
            candidate = self.mount(steps, widgets=widgets, health=health, validate=True)
        except BaseException:
            resume()
            raise

        def rollback():
            try:
                candidate()
            finally:
                resume()

        return candidate, rollback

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
            current = self.pool["window.current"](view=True) or {}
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
            mount_id = getattr(layer, "_mount_id", "")
            if mount_id:
                try:
                    self.registry.remove_layout_mount(mount_id)
                except Exception:  # noqa: BLE001
                    pass
            layer.clear()
            layer.discard_parked()
        self._leases.clear()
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
    hook = SimpleNamespace(suspend=_controller.suspend, fault=_controller.fault)
    registry["ui.slots"]("register", slot="module", entry_id="desktop_customization", factory=lambda: hook)
    registry.publish_service(SERVICE, pool, _controller, methods=("submit",))


def unload_ui(registry):
    global _controller
    if _controller is not None:
        _controller.dispose()
        _controller = None
