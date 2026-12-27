"""独立 Qt 窗口和卡片。跨进程只交换有限尺寸的 RGB32 像素和局部输入。"""

import base64
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QImage, QInputMethodEvent, QKeyEvent, QMouseEvent, QPainter, QWheelEvent
from PyQt5.QtWidgets import QApplication, QWidget

from drifox_zero.loaders._entrypoint import call_entry, check_health
from drifox_zero.loaders._service_worker import encode, receive
from drifox_zero.loaders.process_service import Supervisor, _Worker

_WIDTH, _HEIGHT = 960, 720


class _Views:
    def __init__(self, owner):
        self.owner = owner
        self.widgets = {}
        self.tabs = {}
        self.last = {}
        self.closed = set()
        self.pressed = {}

    def add(self, owner, key, factory, *args, **kwargs):
        if owner != self.owner or key in self.widgets:
            raise ValueError("独立 UI 归属错误或重复注册")
        import inspect

        try:
            parameters = inspect.signature(factory).parameters
        except ValueError, TypeError:
            parameters = {}
        widget = factory(parent=None) if "parent" in parameters else factory()
        if not isinstance(widget, QWidget):
            raise TypeError("独立 UI 必须是 QWidget")
        self.widgets[key] = widget
        signal = getattr(widget, "closed", None)
        if hasattr(signal, "connect"):
            signal.connect(lambda: self.closed.add(key))

    def dump(self):
        state = {}
        for key, widget in self.widgets.items():
            if callable(export := getattr(widget, "dump_live", None)):
                version = getattr(widget, "LIVE_SCHEMA", None)
                if type(version) is not int:
                    raise ValueError("视图迁移缺少版本号")
                state[key] = [version, export()]
        return [state] if state else None

    def restore(self, state):
        for key, (version, data) in state.items():
            widget = self.widgets[key]
            if widget.restore_live(version, data) is not True:
                raise ValueError("视图状态恢复未确认")
            validate = getattr(widget, "validate_live", None)
            if validate is not None and validate() is not True:
                raise ValueError("视图校验失败")

    def show(self, key):
        widget = self.widgets[key]
        widget.show()
        if callable(show := getattr(widget, "show_card", None)):
            show()

    def register_welcome_tab(self, plugin_name, mode_key, label, render_func, **kwargs):
        if plugin_name != self.owner or mode_key in self.tabs or not callable(render_func):
            raise ValueError("欢迎页注册无效")
        self.tabs[mode_key] = render_func

    def register_window(self, plugin_name, window_id, widget_class, *args, **kwargs):
        self.add(plugin_name, window_id, widget_class)

    def register_floating_card(self, plugin_name, card_id, widget_class, *args, **kwargs):
        self.add(plugin_name, card_id, widget_class)

    def frame(self, key, width, height, events, refresh):
        widget = self.widgets[key]
        widget.resize(width, height)
        if not widget.isVisible() and key not in self.closed:
            self.show(key)
        for kind, a, b, flags, buttons, mods in events:
            if kind == QEvent.InputMethod:
                target = widget.focusWidget() or widget
                event = QInputMethodEvent()
                event.setCommitString(b, flags, buttons)
            elif kind in (QEvent.KeyPress, QEvent.KeyRelease):
                target = widget.focusWidget() or widget
                event = QKeyEvent(QEvent.Type(kind), a, Qt.KeyboardModifiers(mods), b)
            else:
                # 固定尺寸或最小尺寸会限制 resize。抓图按目标帧缩放，命中测试要映回实际控件坐标。
                point = QPoint(a * widget.width() // width, b * widget.height() // height)
                target = widget.childAt(point) or widget
                if kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
                    self.pressed[key] = target
                elif kind in (QEvent.MouseMove, QEvent.MouseButtonRelease):
                    target = self.pressed.get(key, target)
                    if kind == QEvent.MouseButtonRelease:
                        self.pressed.pop(key, None)
                local = target.mapFrom(widget, point) if target is not widget else point
                if kind == QEvent.Wheel:
                    pixel, angle, phase, inverted = flags
                    event = QWheelEvent(
                        QPointF(local),
                        QPointF(target.mapToGlobal(local)),
                        QPoint(*pixel),
                        QPoint(*angle),
                        Qt.MouseButtons(buttons),
                        Qt.KeyboardModifiers(mods),
                        Qt.ScrollPhase(phase),
                        inverted,
                    )
                    QApplication.sendEvent(target, event)
                    continue
                if kind == QEvent.MouseButtonPress:
                    target.setFocus()
                event = QMouseEvent(
                    QEvent.Type(kind),
                    QPointF(local),
                    QPointF(target.mapToGlobal(local)),
                    Qt.MouseButton(flags),
                    Qt.MouseButtons(buttons),
                    Qt.KeyboardModifiers(mods),
                )
            QApplication.sendEvent(target, event)
        if key in self.closed:
            self.closed.remove(key)
            widget.hide()
            self.last.pop(key, None)
            self.pressed.pop(key, None)
            return False
        image = widget.grab().toImage()
        if not refresh and image == self.last.get(key):
            return None
        self.last[key] = image
        image = image.scaled(width, height).convertToFormat(QImage.Format_RGB32)
        return base64.b64encode(image.constBits().asstring(width * height * 4)).decode("ascii")


def _serve(channel, directory, config):
    import importlib.util
    import select

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from drifox_zero import distribution

    try:
        distribution.root()
    except RuntimeError:
        distribution.configure(Path(__file__).resolve().parents[3], mode="ui-preview")
    if len(config) == 3:
        # spawn 从磁盘加载新入口时，旧宿主还没有传递数据目录。
        owner, ids, tabs = config
    else:
        owner, ids, tabs, data_dir = config
        # 切到临时快照后仍使用启动该视图的宿主数据目录。
        os.environ["DRIFOX_DATA_DIR"] = data_dir
    os.chdir(directory)
    sys.dont_write_bytecode = True
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    views = _Views(owner)
    entry = Path(directory) / "ui/__init__.py"
    spec = importlib.util.spec_from_file_location("_drifox_remote_ui", entry)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    call_entry(module.register_ui, views)
    if set(views.widgets) != set(ids) or set(views.tabs) != set(tabs):
        raise ValueError("窗口与清单不一致")
    app.processEvents()
    channel.sendall(encode([True, None]))
    while True:
        app.processEvents()
        if not select.select([channel], [], [], 0.02)[0]:
            continue
        try:
            op, args, _ = receive(channel)
            result = None
            if op == "health":
                check_health(module)
            elif op == "tab":
                key, dark = args
                result = views.tabs[key]({"is_dark": dark})
                if not isinstance(result, str) or len(result.encode()) > 512 * 1024:
                    raise ValueError("欢迎页输出无效")
            elif op == "frame":
                result = views.frame(*args)
            elif op == "dump":
                # 拒绝迁移不得导致仍在工作的旧窗口退出（包括导出值过大或不可 JSON 编码）。
                try:
                    packet = encode([True, views.dump()])
                except Exception:
                    packet = encode([False, "无法导出视图状态"])
                channel.sendall(packet)
                continue
            elif op == "restore":
                views.restore(*args)
            else:
                raise ValueError(op)
            channel.sendall(encode([True, result]))
        except EOFError, OSError:
            return


class Controller(Supervisor):
    def __init__(self, name, path, layout, runtime):
        spec = {"actions": ["frame"], "health_interval_ms": 2000}
        super().__init__(SimpleNamespace(name=name, path=path, manifest={"service_process": spec}, runtime=runtime))
        self._versioned = False
        self.layout = layout
        self.owner = name
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ui-frame")

    def _start_worker(self):
        from ..dependencies import base_paths

        ids = tuple(key for key, _, kind in self.layout if kind != "tab")
        tabs = tuple(key for key, _, kind in self.layout if kind == "tab")
        config = self.owner, ids, tabs, str(base_paths.get_app_data_dir().resolve())
        return _Worker(self.path, config, self.timeout, entry=_serve, component="ui")

    def close(self):
        super().close()
        self.executor.shutdown(wait=False, cancel_futures=True)

    def fetch(self, key, width, height, events, refresh, generation):
        data = self._invoke("frame", [key, width, height, events, refresh], {}, generation=generation)
        if data is None or data is False:
            return data
        pixels = base64.b64decode(data, validate=True)
        if len(pixels) != width * height * 4:
            raise ValueError("独立 UI 返回了无效画面")
        return QImage(pixels, width, height, QImage.Format_RGB32).copy()


class RemoteTab:
    """主题是唯一的输入。不同主题不共享返回值，主线程从不等待渲染和进程启动。"""

    def __init__(self, controller, key):
        self.controller = controller
        self.key = key
        self.cache = {}
        self.jobs = {}
        self.timer = QTimer()
        self.timer.setInterval(40)
        self.timer.timeout.connect(self._collect)

    def __call__(self, context):
        dark = bool(context.get("is_dark"))
        status = self.controller.snapshot()
        generation, timestamp, html = self.cache.get(dark, (None, 0, "加载中…"))
        if self.controller._closed:
            return ""
        if generation == status["generation"] and time.monotonic() - timestamp < 2:
            return html
        if dark not in self.jobs:
            if not status["ready"] and not status["pending"]:
                if status["error"]:
                    return "插件进程不可用"
                self.controller.reload()
            self.jobs[dark] = self.controller.executor.submit(self._render, dark)
            self.timer.start()
        return html

    def _render(self, dark):
        controller = self.controller
        if not controller._ready.wait(controller.timeout * 2):
            raise TimeoutError("欢迎页未就绪")
        generation = controller.snapshot()["generation"]
        value = controller._invoke("tab", [self.key, dark], {}, generation=generation)
        if not isinstance(value, str) or len(value.encode()) > 512 * 1024:
            raise ValueError("欢迎页输出无效")
        return generation, value

    def _collect(self):
        if self.controller._closed:
            self.timer.stop()
            return
        changed = False
        for dark, future in tuple(self.jobs.items()):
            if not future.done():
                continue
            del self.jobs[dark]
            try:
                generation, html = future.result()
                if generation != self.controller.snapshot()["generation"]:
                    self({"is_dark": dark})
                    continue
            except Exception:
                generation = self.controller.snapshot()["generation"]
                html = "插件进程不可用"
            old = self.cache.get(dark)
            changed |= not old or old[2] != html
            self.cache[dark] = generation, time.monotonic(), html
        if not self.jobs:
            self.timer.stop()
        if changed:
            from ..dependencies import base_events, event_bus

            try:
                event_bus().publish(base_events.EV_WELCOME_TAB_REFRESHED, mode_key=self.key)
            except RuntimeError:
                # 宿主已退出，丢弃最后一帧。
                self.timer.stop()


class RemoteWidget(QWidget):
    closed = pyqtSignal()

    def __init__(self, parent=None, **context):
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_InputMethodEnabled)
        self._frame = self._future = self._generation = None
        self._events = []
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def show_card(self):
        self.show()
        self.setFocus()

    def hide_card(self):
        self.hide()

    def showEvent(self, event):
        status = self.controller.snapshot()
        if not status["pending"] and not status["ready"] and not status["error"]:
            self.controller.reload()
        self._timer.start(20)

    def hideEvent(self, event):
        self._timer.stop()
        self._events.clear()

    def _tick(self):
        image = None
        if self._future is not None:
            if not self._future.done():
                return
            try:
                image = self._future.result()
                if image is False:
                    self._future = self._frame = None
                    self.hide()
                    self.closed.emit()
                    return
                if image is not None:
                    self._frame = image
                    self.update()
            except Exception:
                self._frame = None
                self.update()
            self._future = None
        status = self.controller.snapshot()
        if not status["ready"]:
            self._events.clear()
            self._frame = None
            self.update()
            self._timer.setInterval(150)
            return
        changed = status["generation"] != self._generation
        if changed:
            # 等新进程的首帧到达再接收输入，避免用户看着旧按钮却点击了新操作。
            self._events.clear()
            self._frame = None
            self.update()
            self._generation = status["generation"]
        events, self._events = self._events, []
        self._timer.setInterval(30 if events or image is not None else 125)
        self._future = self.controller.executor.submit(
            self.controller.fetch,
            self.key,
            min(_WIDTH, max(self.width(), 1)),
            min(_HEIGHT, max(self.height(), 1)),
            events,
            changed or self._frame is None,
            self._generation,
        )

    def _input(self, event):
        if self._frame is None or len(self._events) >= 64:
            return
        if isinstance(event, QInputMethodEvent):
            # 预编辑由本地输入法负责，只传已确认文本及替换范围。
            text = event.commitString()
            if len(text) > 4096:
                event.ignore()
                return
            if text or event.replacementLength():
                self._events.append(
                    [int(event.type()), 0, text, event.replacementStart(), event.replacementLength(), 0]
                )
                self._timer.start(15)
            return
        if isinstance(event, QKeyEvent):
            fields = event.key(), event.text()[:512], 0, 0
        else:
            if isinstance(event, QWheelEvent):
                pixel, angle = event.pixelDelta(), event.angleDelta()
                flags = [[pixel.x(), pixel.y()], [angle.x(), angle.y()], int(event.phase()), event.inverted()]
                event.accept()
            else:
                flags = int(event.button())
            fields = (
                event.x() * min(_WIDTH, self.width()) // max(self.width(), 1),
                event.y() * min(_HEIGHT, self.height()) // max(self.height(), 1),
                flags,
                int(event.buttons()),
            )
        self._events.append([int(event.type()), *fields, int(event.modifiers())])
        self._timer.start(15)

    mousePressEvent = mouseReleaseEvent = mouseDoubleClickEvent = mouseMoveEvent = _input
    keyPressEvent = keyReleaseEvent = wheelEvent = inputMethodEvent = _input

    def paintEvent(self, event):
        painter = QPainter(self)
        if self._frame is not None:
            painter.drawImage(self.rect(), self._frame)
        else:
            status = self.controller.snapshot()
            painter.drawText(self.rect(), Qt.AlignCenter, "插件进程不可用" if status["error"] else "插件启动中…")
        painter.end()


def mount(registry, name, path, spec, runtime=None):
    if (
        not isinstance(spec, dict)
        or set(spec) - {"windows", "cards", "tabs", "lazy"}
        or type(spec.get("lazy", False)) is not bool
    ):
        raise ValueError("ui_process 声明无效")
    layout = []
    used = set()
    for kind in ("windows", "cards", "tabs"):
        for item in spec.get(kind, []):
            key = item["id"]
            title = item.get("title", key)
            if not isinstance(key, str) or not key or key in used or not isinstance(title, str):
                raise ValueError("窗口或卡片 ID 重复或无效")
            container = item.get("container", "right") if kind == "cards" else None
            if kind == "cards" and container not in {"left", "right", "top", "bottom", "full"}:
                raise ValueError("未知卡片容器")
            if kind == "tabs":
                container = "tab"
            used.add(key)
            layout.append((key, title, container))
    if not 1 <= len(layout) <= 16:
        raise ValueError("独立 UI 需要 1 到 16 个视图")
    prior = registry._isolated_ui.get(name)
    if prior:
        if prior.path != path or prior.layout != layout:
            raise ValueError("改变独立 UI 布局需要重新启用")
        status = prior.snapshot()
        if not spec.get("lazy") or status["pending"] or status["generation"] or status["error"]:
            prior.reload()
    else:
        if any(
            used.intersection(table)
            for table in (registry._windows, registry._floating_cards, registry._sidebar_items, registry._welcome_tabs)
        ):
            raise ValueError("独立 UI ID 已占用")
        if registry.is_loaded(name):
            raise ValueError("改变隔离方式需要重新启用")
        controller = Controller(name, path, layout, runtime)
        registry._isolated_ui[name] = controller
        try:
            for key, title, container in layout:
                if container == "tab":
                    registry.register_welcome_tab(name, key, title, RemoteTab(controller, key))
                    continue
                proxy = type("RemoteView", (RemoteWidget,), {"controller": controller, "key": key})
                if container:
                    registry.register_floating_card(name, key, proxy, container, title)
                    registry.register_sidebar_item(name, key, title, card_id=key)
                else:
                    registry.register_window(name, key, proxy, title, register_command=False)
            if spec.get("tabs"):
                registry._schedule_welcome_refresh()
            registry._loaded_plugins.add(name)
            registry._plugin_paths[name] = str(path)
            if not spec.get("lazy"):
                controller.reload()
        except Exception:
            registry.unload_plugin(name)
            raise
    registry._ui_signatures[name] = registry._compute_ui_signature(path)
    return True
