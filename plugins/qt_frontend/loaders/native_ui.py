"""可信原生视图。每个实例有自己的业务进程，主线程不等待业务返回。"""

import json
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from weakref import ref

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import QObject, QTimer, pyqtSignal, pyqtSlot
from PyQt5.QtWidgets import QApplication, QLabel, QWidget

from drifox_zero.loaders.process_service import Supervisor, _Worker


class _Process(Supervisor):
    def __init__(self, group):
        super().__init__(group.plugin)
        self._runtime = None  # 多个窗口由视图组统一向运行监控报告。
        self._versioned = False
        self.actions = tuple(group.actions)
        self.data_dir = group.data_dir

    def _start_worker(self):
        from .view_worker import serve

        return _Worker(self.path, (self.actions, self.data_dir), self.timeout, entry=serve, component="ui")


class ViewPort(QObject):
    """单实例串行执行。只合并相邻的可替换状态，按钮等离散操作保序。"""

    _finished = pyqtSignal(object)

    def __init__(self, group, widget):
        super().__init__(widget)
        self.group = group
        self.view = ref(widget)
        self.supervisor = _Process(group)
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="view-worker")
        self.error = ""
        self.closed = False
        self.pending = deque()
        self.active = None
        self._finished.connect(self._receive)
        # 不能把 close 放在已经被 Qt 析构的子对象的排队槽里。
        widget.destroyed.connect(self.close)
        self.watch = QTimer(self)
        self.watch.timeout.connect(self._check_health)
        self.watch.start(500)
        group.ports.add(self)
        self.supervisor.reload()

    def submit(self, action, payload, callback, *, replace=False):
        if self.closed or action not in self.supervisor.actions or not callable(callback):
            return False
        item = action, payload, callback, replace
        if replace and self.pending and self.pending[-1][3] and self.pending[-1][0] == action:
            self.pending[-1] = item
        elif len(self.pending) >= 32:
            self._fail("操作积压")
            return False
        else:
            self.pending.append(item)
        self._dispatch()
        return True

    def _dispatch(self):
        if self.closed or self.active is not None or not self.pending:
            return
        action, payload, self.active, _ = self.pending.popleft()
        self.executor.submit(self._run, action, payload)

    def _run(self, action, payload):
        # 信号始终从后台线程发出，即使请求立刻完成也不会同步重入插件。
        try:
            result = self.supervisor._invoke(action, [payload], {})
        except Exception as exc:
            result = exc
        try:
            if not self.closed:
                self._finished.emit(result)
        except RuntimeError:
            pass  # Qt 已销毁该视图。

    @pyqtSlot(object)
    def _receive(self, result):
        callback = self.active
        if self.closed or callback is None:
            return
        try:
            if isinstance(result, Exception):
                raise result
            callback(result)
        except (Exception, SystemExit) as exc:
            logger.exception("插件 {} 的业务调用或原生视图回调失败", self.group.plugin.name)
            self._fail(type(exc).__name__)
        finally:
            self.active = None
        self._dispatch()

    def _check_health(self):
        if not self.closed and (error := self.supervisor.snapshot()["error"]):
            self._fail(error)

    def _fail(self, error):
        self.error = error
        self.close()
        if widget := self.view():
            if not sip.isdeleted(widget):
                for timer in widget.findChildren(QTimer):
                    timer.stop()
                widget.setEnabled(False)
                label = QLabel("插件业务进程已停止，请重新启用插件", widget)
                label.setStyleSheet("color: white; background: #913625; padding: 8px;")
                label.adjustSize()
                label.show()
                label.raise_()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.pending.clear()
        self.active = None
        if not sip.isdeleted(self.watch):
            self.watch.stop()
        self.group.ports.discard(self)
        if self.error:
            self.group.failure = self.error
        self.supervisor.close()
        self.executor.shutdown(wait=False, cancel_futures=True)


class NativeViews:
    """注册期间只提供本插件的卡片和窗口接口，保留原 Qt 父子关系、上下文与侧栏。"""

    def __init__(self, registry, owner, path, config, runtime):
        from ..dependencies import base_paths

        if not isinstance(config, dict) or set(config) - {"actions", "timeout_ms", "health_interval_ms"}:
            raise ValueError("ui_worker 声明无效")
        actions = config.get("actions")
        if (
            not isinstance(actions, list)
            or not actions
            or any(
                not isinstance(name, str) or name.startswith("_") or name in {"health", "dump", "restore"}
                for name in actions
            )
        ):
            raise ValueError("ui_worker 动作无效")
        if not (path / "ui/worker.py").is_file():
            raise ValueError("缺少 ui/worker.py")
        self.actions = tuple(actions)
        self.data_dir = str(base_paths.get_app_data_dir().resolve())
        self.plugin = SimpleNamespace(
            name=owner, path=path, manifest={"service_process": {"health_interval_ms": 2000, **config}}, runtime=runtime
        )
        self.registry = registry
        self.ports = set()
        self.failure = ""
        self.states = {}
        self.closed = False
        _Process(self)  # 在替换旧注册前校验超时、动作重名等约束，不启动进程。

    def snapshot(self):
        statuses = [port.supervisor.snapshot() for port in tuple(self.ports)]
        return {
            "pending": any(s["pending"] for s in statuses),
            "ready": any(s["ready"] for s in statuses),
            "error": self.failure or next((s["error"] for s in statuses if s["error"]), ""),
        }

    def capture(self):
        """按窗口、卡片保存最近一次已经显示的状态，绝不等待在途请求。"""
        from drifox_zero.loaders._service_worker import encode

        for window_id, cards in self.registry._card_widget_instances.items():
            for key, view in cards.items():
                info = self.registry._floating_cards.get(key)
                if info is None or info.plugin_name != self.plugin.name or sip.isdeleted(view):
                    continue
                if callable(dump := getattr(view, "dump_live", None)):
                    state = dump()
                    if state is not None:
                        # 不让新插件持有旧代对象，执行与业务进程相同的 JSON 大小限制。
                        self.states[window_id, key] = json.loads(encode([view.LIVE_SCHEMA, state])[4:])

    def restore(self, window_id, key, widget):
        state = self.states.pop((window_id, key), None)
        if state is not None and widget.restore_live(*state) is not True:
            raise RuntimeError("原生插件视图未接受状态")

    def _bind(self, name, key, widget_class):
        tables = self.registry._floating_cards, self.registry._windows, self.registry._sidebar_items
        if not isinstance(key, str) or not key or any(key in table for table in tables):
            raise ValueError("插件视图标识为空或已被占用")
        if name != self.plugin.name or not issubclass(widget_class, QWidget):
            raise ValueError("原生插件视图归属错误")
        if not callable(getattr(widget_class, "bind_worker", None)):
            raise ValueError("原生插件缺少 bind_worker")
        group = self

        class NativeView(widget_class):
            def __init__(self, *args, **kwargs):
                if group.closed:
                    raise RuntimeError("原生视图已卸载")
                try:
                    super().__init__(*args, **kwargs)
                except SystemExit as exc:
                    raise RuntimeError("原生视图构造失败") from exc
                port = ViewPort(group, self)
                try:
                    self.bind_worker(port)
                except (Exception, SystemExit) as exc:
                    port.close()
                    raise RuntimeError("业务绑定失败") from exc

        return NativeView

    def register_floating_card(self, plugin_name, card_id, widget_class, container, title="", **kwargs):
        self.registry.register_floating_card(
            plugin_name, card_id, self._bind(plugin_name, card_id, widget_class), container, title, **kwargs
        )
        self.registry.register_sidebar_item(plugin_name, card_id, title or card_id, card_id=card_id)

    def register_window(self, plugin_name, window_id, widget_class, *args, **kwargs):
        self.registry.register_window(
            plugin_name, window_id, self._bind(plugin_name, window_id, widget_class), *args, **kwargs
        )

    def activate(self):
        self.closed = False
        if observe := getattr(self.plugin.runtime, "observe_process", None):
            observe(self)
        if app := QApplication.instance():
            app.aboutToQuit.connect(self.close)
        return self

    def close(self):
        if self.closed:
            return
        self.closed = True
        if app := QApplication.instance():
            try:
                app.aboutToQuit.disconnect(self.close)
            except TypeError, RuntimeError:
                pass
        for port in tuple(self.ports):
            port.close()
