"""独立 Qt 窗口和卡片。跨进程只交换有界的透明画面和局部输入。"""

import base64
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from weakref import WeakSet

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QPoint, QPointF, QSize, QSocketNotifier, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QImage, QInputMethodEvent, QKeyEvent, QMouseEvent, QPainter, QWheelEvent
from PyQt5.QtWidgets import QApplication, QWidget

from drifox_zero.loaders._entrypoint import call_entry, check_health
from drifox_zero.loaders._service_worker import encode, receive
from drifox_zero.loaders.process_service import Supervisor

from ._view_frame import ViewWorker, appearance, apply_appearance, destination, layout_metrics, render, send_frame


class _Views:
    def __init__(self, owner, style=None):
        self.style = style or {}
        self.owner = owner
        self.widgets = {}
        self.tabs = {}
        self.last = {}
        self.closed = set()
        self.pressed = {}
        self.hovered = {}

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
        if self.style and callable(bind := getattr(widget, "set_context_provider", None)):
            bind(
                lambda: {
                    "colors": self.style["colors"].copy(),
                    **{name: self.style[name] for name in ("font_family", "font_size", "is_dark")},
                }
            )
        signal = getattr(widget, "closed", None)
        if signal is not None and hasattr(signal, "connect"):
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

    def _hover(self, key, target=None):
        previous = self.hovered.pop(key, None)
        if previous is not target:
            if previous is not None and not sip.isdeleted(previous):
                previous.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
                QApplication.sendEvent(previous, QEvent(QEvent.Type.Leave))
            if target is not None:
                target.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, True)
                QApplication.sendEvent(target, QEvent(QEvent.Type.Enter))
        if target is not None and not sip.isdeleted(target):
            self.hovered[key] = target

    def hide(self, key):
        self._hover(key)
        self.pressed.pop(key, None)
        self.last.pop(key, None)
        self.widgets[key].hide()

    def __getitem__(self, name):
        if name != "ui.slots":
            raise KeyError(name)
        return self.slots

    def slots(self, action, *, slot="", entry_id="", **options):
        # 子进程只在本地创建清单中允许的视图，父进程仍核对完整的入口集合。
        supported = {"window": ["widget_class"], "card:floating": ["widget_class", "container"],
                     "welcome:tab": ["label", "render_func"]}
        if action == "list":
            return [dict(id=k, kind="panel", description=k, required=fields, optional=[])
                    for k, fields in supported.items()]
        if action != "register" or slot not in supported or not entry_id:
            raise ValueError("独立 UI 入口无效")
        if slot == "welcome:tab":
            render = options["render_func"]
            if entry_id in self.tabs or not callable(render):
                raise ValueError("欢迎页注册无效")
            self.tabs[entry_id] = render
        else:
            self.add(self.owner, entry_id, options["widget_class"])
        return True

    def frame(self, key, width, height, events, refresh, ratio=None, style=None):
        widget = self.widgets[key]
        if style and style != self.style:
            self.style = style
            apply_appearance(style)
            for view in self.widgets.values():
                update = getattr(view, "refresh_style", None) or getattr(view, "_apply_latest_theme", None)
                if callable(update):
                    update()
            self.last.clear()
        widget.resize(width, height)
        if not widget.isVisible() and key not in self.closed:
            self.show(key)
        for kind, a, b, flags, buttons, mods in events:
            if kind == QEvent.Type.Leave:
                self._hover(key)
                continue
            if kind == QEvent.Type.InputMethod:
                target = widget.focusWidget() or widget
                event = QInputMethodEvent()
                event.setCommitString(b, flags, buttons)
            elif kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
                target = widget.focusWidget() or widget
                event = QKeyEvent(QEvent.Type(kind), a, Qt.KeyboardModifiers(mods), b)
            else:
                # 新宿主按用户实际看到的上一帧计算控件坐标。旧宿主仍按代理尺寸传输。
                point = QPoint(a, b) if ratio else QPoint(a * widget.width() // width, b * widget.height() // height)
                target = widget.childAt(point) or widget
                if kind == QEvent.Type.MouseMove:
                    self._hover(key, target if widget.rect().contains(point) else None)
                if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
                    self.pressed[key] = target
                elif kind in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease):
                    target = self.pressed.get(key, target)
                    if kind == QEvent.Type.MouseButtonRelease:
                        self.pressed.pop(key, None)
                if sip.isdeleted(target):
                    continue
                local = target.mapFrom(widget, point) if target is not widget else point
                if kind == QEvent.Type.Wheel:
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
                if kind == QEvent.Type.MouseButtonPress and target.focusPolicy() & Qt.FocusPolicy.ClickFocus:
                    target.setFocus(Qt.FocusReason.MouseFocusReason)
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
            self.hide(key)
            return False
        if ratio:
            image = render(widget, ratio)
            previous = self.last.get(key)
            target = self.hovered.get(key)
            metrics = layout_metrics(widget, target if target is not None and not sip.isdeleted(target) else None)
            if not refresh and previous is not None and previous[0] == metrics and previous[1] == image:
                return None
            self.last[key] = metrics, image
            return image
        # 旧宿主在重启前仍然只能解码原有的帧格式。
        image = widget.grab().toImage()
        if not refresh and image == self.last.get(key):
            return None
        self.last[key] = image
        image = image.scaled(width, height).convertToFormat(QImage.Format_RGB32)
        return base64.b64encode(image.constBits().asstring(width * height * 4)).decode("ascii")


def _serve(channel, directory, config):
    import importlib.util

    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from drifox_zero import distribution

    try:
        distribution.root()
    except RuntimeError:
        distribution.configure(Path(__file__).resolve().parents[3], mode="ui-preview")
    style = None
    if len(config) == 5:
        *config, style = config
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
    if style:
        apply_appearance(style)
    views = _Views(owner, style)
    ui = Path(directory) / "ui"
    if (ui / "pyqt5").is_dir():
        ui = ui / "pyqt5"
    entry = ui / "__init__.py"
    spec = importlib.util.spec_from_file_location("_drifox_remote_ui", entry)
    if spec is None or spec.loader is None:
        raise ImportError("无法装载独立 UI 入口")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    call_entry(module.register_ui, views)
    if set(views.widgets) != set(ids) or set(views.tabs) != set(tabs):
        raise ValueError("窗口与清单不一致")
    app.processEvents()
    channel.sendall(encode([True, None]))
    # 让子进程的 Qt 主循环自行分派定时器、动画和输入。只在有消息时读取套接字。
    notifier = QSocketNotifier(channel.fileno(), QSocketNotifier.Type.Read)

    def serve_one():
        notifier.setEnabled(False)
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
                if isinstance(result, QImage):
                    send_frame(channel, result, views.last[args[0]][0])
                    return
            elif op == "hide":
                views.hide(*args)
            elif op == "dump":
                # 拒绝迁移不得导致仍在工作的旧窗口退出（包括导出值过大或不可 JSON 编码）。
                try:
                    packet = encode([True, views.dump()])
                except Exception:
                    packet = encode([False, "无法导出视图状态"])
                channel.sendall(packet)
                return
            elif op == "restore":
                views.restore(*args)
            else:
                raise ValueError(op)
            channel.sendall(encode([True, result]))
        except Exception, SystemExit:
            # 异常不能越过 Qt 槽。退出本代并由宿主处理回滚，未确认的输入不得重放。
            app.quit()
            return
        finally:
            notifier.setEnabled(True)

    notifier.activated.connect(serve_one)
    app.exec_()


class Controller(Supervisor):
    def __init__(self, name, path, layout, runtime):
        spec = {"actions": ["frame"], "health_interval_ms": 2000}
        super().__init__(SimpleNamespace(name=name, path=path, manifest={"service_process": spec}, runtime=runtime))
        self._versioned = False
        self.style = appearance() if any(kind != "tab" for _, _, kind in layout) else None
        self.visible = WeakSet()
        self.layout = layout
        self.owner = name
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ui-frame")

    def _start_worker(self):
        from ..dependencies import base_paths

        ids = tuple(key for key, _, kind in self.layout if kind != "tab")
        tabs = tuple(key for key, _, kind in self.layout if kind == "tab")
        config = self.owner, ids, tabs, str(base_paths.get_app_data_dir().resolve())
        return ViewWorker(self.path, (*config, self.style), self.timeout, entry=_serve, component="ui")

    def close(self):
        super().close()
        self.executor.shutdown(wait=False, cancel_futures=True)

    def fetch(self, key, width, height, events, refresh, generation, ratio, style):
        data = self._invoke("frame", [key, width, height, events, refresh, ratio, style], {}, generation=generation)
        if data is None or data is False or isinstance(data, tuple):
            return data
        raise ValueError("独立 UI 返回了无效画面")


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
    heightChanged = pyqtSignal()
    _returned = pyqtSignal()

    def __init__(self, parent=None, **context):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled)
        self._frame = self._future = self._generation = None
        self._source = QSize()
        self._minimum = self._preferred = QSize(0, 0)
        self._epoch = 0
        self._events = []
        self._drag = False
        self._style = appearance()
        self._shown = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._tick)
        self._returned.connect(self._collect)

    def _bounded(self, hint):
        # 子进程的尺寸只是建议。不能让超大控件撑开主窗口或挤掉整个对话区。
        host = self.window()
        if host is None or host is self:
            return hint.boundedTo(QSize(960, 720))
        return hint.boundedTo(QSize(min(960, host.width() * 3 // 4), min(720, host.height() * 5 // 6)))

    def minimumSizeHint(self):
        return self._bounded(self._minimum) if self.parentWidget() is not None else QSize(0, 0)

    def sizeHint(self):
        if not self._preferred.isEmpty():
            return self._bounded(self._preferred)
        host = self.window() or self
        return QSize(440, min(440, max(220, host.height() // 2)))

    def show_card(self):
        self.show()
        self.setFocus()

    def hide_card(self):
        self.hide()

    def _request(self):
        if self.isVisible() and not self.controller._closed and self._future is None:
            self._timer.start(0)

    def refresh_style(self):
        self._style = appearance()
        self.controller.style = self._style
        self._request()

    def showEvent(self, a0):
        self.controller.visible.add(self)
        status = self.controller.snapshot()
        if not status["pending"] and not status["ready"] and not status["error"] and not self.controller._closed:
            self.controller.reload()
        self._shown = None
        self.refresh_style()

    def resizeEvent(self, a0):
        self._request()

    def hideEvent(self, a0):
        self._timer.stop()
        self.unsetCursor()
        self._epoch += 1
        self._events.clear()
        self._frame = self._shown = None
        self._drag = False
        controller = self.controller
        controller.visible.discard(self)
        if not controller._closed and self._generation and not any(w.key == self.key for w in controller.visible):
            controller.executor.submit(controller._invoke, "hide", [self.key], {}, generation=self._generation)

    def leaveEvent(self, a0):
        self.unsetCursor()
        if (
            self._frame is not None
            and len(self._events) < 64
            and (not self._events or self._events[-1][0] != QEvent.Type.Leave)
        ):
            self._events.append([int(QEvent.Type.Leave), 0, 0, 0, 0, 0])
            self._request()
        super().leaveEvent(a0)

    def _viewport(self):
        return min(4096, max(1, self.width())), min(4096, max(1, self.height())), self.devicePixelRatioF(), self._style

    def _finish(self, future):
        try:
            self._returned.emit()
        except RuntimeError:
            pass  # Qt 已销毁代理。

    def _collect(self):
        future, self._future = self._future, None
        if future is None or not self.isVisible() or self.controller._closed:
            return
        if self._sent_epoch != self._epoch or self._generation != self.controller.snapshot()["generation"]:
            self._request()
            return
        try:
            result = future.result()
        except Exception:
            self._frame = self._shown = None
            self.update()
            self._timer.start(80)
            return
        if result is False:
            self._frame = self._shown = None
            self.hide()
            self.closed.emit()
            return
        if result is not None and self._sent == self._viewport():
            self._frame, self._source, minimum, preferred, cursor = result
            if self.cursor().shape() != cursor:
                self.setCursor(cursor)
            self._shown = self._sent
            if (self._minimum, self._preferred) != (minimum, preferred):
                self._minimum, self._preferred = minimum, preferred
                self.updateGeometry()
                self.heightChanged.emit()
            self.update()
        if self._events or self._sent != self._viewport() or self._shown is None:
            self._request()
        else:
            # 静态卡片降低请求频率，输入无需等下一次轮询。每个代理最多一个在途帧。
            elapsed = int((time.monotonic() - self._started) * 1000)
            self._timer.start(max(1, 16 - elapsed) if result is not None else 60)

    def _tick(self):
        if self.controller._closed or self._future is not None or not self.isVisible():
            return
        status = self.controller.snapshot()
        if not status["ready"] or self._generation != status["generation"]:
            self._events.clear()
            self.unsetCursor()
            self._drag = False
            self._frame = self._shown = None
            self._generation = status["generation"]
            self.update()
            if not status["ready"]:
                self._timer.start(40 if status["pending"] else 150)
                return
        events, self._events = self._events, []
        self._sent_epoch = self._epoch
        self._sent = self._viewport()
        width, height, ratio, style = self._sent
        self._started = time.monotonic()
        self._future = self.controller.executor.submit(
            self.controller.fetch,
            self.key,
            width,
            height,
            events,
            self._sent != self._shown,
            self._generation,
            ratio,
            style,
        )
        self._future.add_done_callback(self._finish)

    def _input(self, a0):
        event = a0
        if self._frame is None or self._generation != self.controller.snapshot()["generation"]:
            return
        if self._shown != self._viewport() and not self._drag:
            return
        kind = int(event.type())
        if isinstance(event, QInputMethodEvent):
            text = event.commitString()
            if len(text) > 4096:
                event.ignore()
                return
            if not text and not event.replacementLength():
                return
            fields = 0, text, event.replacementStart(), event.replacementLength()
            mods = 0
        elif isinstance(event, QKeyEvent):
            fields = event.key(), event.text()[:512], 0, 0
            mods = int(event.modifiers())
        else:
            rect = destination(self.size(), self._source)
            if rect.isEmpty() or not (rect.contains(event.pos()) or self._drag):
                if kind == QEvent.Type.MouseMove:
                    self.leaveEvent(event)
                event.ignore()
                return
            if isinstance(event, QWheelEvent):
                pixel, angle = event.pixelDelta(), event.angleDelta()
                flags = [[pixel.x(), pixel.y()], [angle.x(), angle.y()], int(event.phase()), event.inverted()]
                event.accept()
            else:
                flags = int(event.button())
                if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
                    self._drag = True
                elif kind == QEvent.Type.MouseButtonRelease:
                    self._drag = False
            fields = (
                (event.x() - rect.x()) * self._source.width() // rect.width(),
                (event.y() - rect.y()) * self._source.height() // rect.height(),
                flags,
                int(event.buttons()),
            )
            mods = int(event.modifiers())
        sample = [kind, *fields, mods]
        if kind == QEvent.Type.MouseMove and self._events and self._events[-1][0] == kind:
            self._events[-1] = sample
        elif len(self._events) < 64:
            self._events.append(sample)
        self._request()

    mousePressEvent = mouseReleaseEvent = mouseDoubleClickEvent = mouseMoveEvent = _input
    keyPressEvent = keyReleaseEvent = wheelEvent = inputMethodEvent = _input

    def paintEvent(self, a0):
        painter = QPainter(self)
        if self._frame is not None:
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.drawImage(destination(self.size(), self._source), self._frame)
        else:
            status = self.controller.snapshot()
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, "插件进程不可用" if status["error"] else "插件启动中…"
            )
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
        if not isinstance(prior, Controller) or prior.path != path or prior.layout != layout:
            raise ValueError("改变独立 UI 布局需要重新启用")
        status = prior.snapshot()
        if not spec.get("lazy") or status["pending"] or status["generation"] or status["error"]:
            # 在发起换代的同一轮事件中清除未发出的输入。否则在途帧的回调可能在
            # 候选进程启动期间重新启动定时器，把上一帧的点击发给旧进程。
            for widget in tuple(prior.visible):
                widget._events.clear()
                widget._drag = False
            prior.reload()
    else:
        if any(
            used.intersection(table)
            for table in (registry._windows, registry._floating_cards, registry._sidebar_items, registry._welcome_tabs)
        ):
            raise ValueError("独立 UI ID 已占用")
        if registry.is_loaded(name):
            raise ValueError("改变隔离方式需要重新启用")
        from ..capabilities.slots import mount_proxy

        controller = Controller(name, path, layout, runtime)
        registry._isolated_ui[name] = controller
        try:
            for key, title, container in layout:
                if container == "tab":
                    mount_proxy(registry, name, "welcome:tab", key, label=title, render_func=RemoteTab(controller, key))
                    continue
                proxy = type("RemoteView", (RemoteWidget,), {"controller": controller, "key": key})
                if container:
                    mount_proxy(
                        registry, name, "card:floating", key, widget_class=proxy, container=container,
                        title=title, metadata={"primary_entry": "sidebar"},
                    )
                else:
                    mount_proxy(registry, name, "window", key, widget_class=proxy, title=title, register_command=False)
            if spec.get("tabs"):
                registry._schedule_welcome_refresh(name)
            registry._loaded_plugins.add(name)
            registry._plugin_paths[name] = str(path)
            if not spec.get("lazy"):
                controller.reload()
        except Exception:
            registry.unload_plugin(name)
            raise
    registry._ui_signatures[name] = registry._compute_ui_signature(path)
    return True
