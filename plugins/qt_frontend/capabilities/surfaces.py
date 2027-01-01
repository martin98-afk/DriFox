"""Qt 原窗口装饰。只有在进程内获得授权的 UI 插件能获取控件或注册绘制。"""

from __future__ import annotations

import inspect
from time import monotonic

from loguru import logger
from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject, QPoint, QRect, Qt, QTimer
from PyQt5.QtGui import QCursor, QPainter, QRegion
from PyQt5.QtWidgets import QWidget

from .resources import _main, _ui_thread

# 语义名固定，布局升级时仅此处适配。保护负责原生交互的绘制。
_TARGETS = {
    "window": "主窗口",
    "window.base": "整窗底色",
    "sidebar": "侧栏背景",
    "chat": "对话区背景",
    "chat.scene": "主题场景",
    "chat.header": "会话栏",
    "chat.viewport": "对话滚动视口",
    "chat.content": "消息容器",
    "workbench": "工作台背景",
    "composer": "输入卡片",
    "composer.glow": "输入框底光",
    "composer.editor": "文本编辑器",
    "composer.toolbar": "输入工具栏",
    "composer.send": "发送或停止按钮",
    "bubble.user": "用户气泡",
    "bubble.assistant": "助手气泡",
}
_REPLACE = {
    "window.base",
    "sidebar",
    "chat",
    "workbench",
    "composer",
    "composer.glow",
    "composer.toolbar",
    "bubble.user",
    "bubble.assistant",
}


def _alive(widget):
    return isinstance(widget, QWidget) and not sip.isdeleted(widget)


def _child(parent, name):
    return parent.findChild(QWidget, name) if _alive(parent) else None


def _targets(chat, wanted):
    root = chat.window()
    frame = getattr(root, "_chat_frame", None)
    card = _child(chat, "_input_card") if wanted.startswith("composer") or not wanted else None
    content = getattr(chat, "chat_container", None)
    area = getattr(chat, "chat_scroll_area", None)
    fixed = {
        "window": root,
        "window.base": getattr(root, "_window_base_layer", None),
        "sidebar": getattr(root, "_tab_frame", None),
        "chat": frame,
        "chat.header": getattr(chat, "_session_bar", None),
        "chat.content": content,
        "workbench": getattr(root, "_workbench_frame", None),
        "composer": card,
        "composer.glow": getattr(chat, "_input_glow_underlay", None),
        "composer.send": getattr(getattr(chat, "input_area", None), "send_btn", None),
    }
    if _alive(area) and wanted in ("", "chat.viewport"):
        fixed["chat.viewport"] = area.viewport()
    if wanted in ("", "composer.toolbar"):
        fixed["composer.toolbar"] = _child(chat, "bottomToolbarStrip")
    if _alive(card) and wanted in ("", "composer.editor"):
        fixed["composer.editor"] = next(
            (w for w in card.findChildren(QWidget) if type(w).__name__ == "SendableTextEdit"), None
        )
    for key, widget in fixed.items():
        if (not wanted or wanted == key) and _alive(widget):
            yield key, widget
    if _alive(frame) and wanted in ("", "chat.scene"):
        for child in frame.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
            if type(child).__name__ == "SceneLayer":
                yield "chat.scene", child
    if _alive(content) and (not wanted or wanted.startswith("bubble.")):
        for message in content.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
            key = "bubble." + str(getattr(message, "role", ""))
            if key not in _TARGETS or (wanted and key != wanted):
                continue
            for bubble in message.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
                if type(bubble).__name__ == "MessageBubble":
                    yield key, bubble


def _find(reg, target, window_id):
    for wid, chat in reg.chat_window_snapshot().items():
        if (window_id and wid != window_id) or not _alive(chat) or not chat.isVisible():
            continue
        for key, w in _targets(chat, target):
            yield w, (wid, chat, key)


def _welcome(chat):
    bar = getattr(chat, "_session_bar", None)
    return bool(getattr(chat, "_welcome_layout_active", False) or getattr(bar, "_welcome_active", False))


def _state(w, binding):
    wid, chat, key = binding
    root = chat.window()
    send = getattr(getattr(chat, "input_area", None), "send_btn", None)
    origin = w.mapToGlobal(QPoint()) - root.mapToGlobal(QPoint())
    return dict(
        target=key,
        window_id=wid,
        geometry=QRect(origin, w.size()).getRect(),
        visible=w.isVisible() and not root.isMinimized(),
        active=root.isActiveWindow(),
        welcome=_welcome(chat),
        busy=_alive(send) and bool(getattr(send, "is_stop_mode", lambda: False)()),
        send_enabled=_alive(send) and bool(getattr(send, "_send_enabled", send.isEnabled())),
        dpr=w.devicePixelRatioF(),
    )


class _Overlay(QWidget):
    def __init__(self, parent, owner):
        super().__init__(parent)
        self.owner = owner
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.setFocusPolicy(Qt.NoFocus)
        self.setGeometry(parent.rect())

    def paintEvent(self, event):
        self.owner.draw(self.parentWidget(), self, event)


class _Decoration(QObject):
    def __init__(self, reg, scope, target, window_id, paint, layer, fps, pause, when):
        super().__init__()
        self.reg, self.scope, self.target, self.window_id = reg, scope, target, window_id
        self.paint, self.layer, self.pause = paint, layer, pause
        self.when = when
        self.items = {}
        self.start = monotonic()
        self.count = 0
        self.cost = 0.0
        self.scan = QTimer(self)
        self.scan.timeout.connect(self.sync)
        self.frames = QTimer(self)
        self.frames.timeout.connect(self.update)
        self.fps = fps

    def sync(self):
        if self.scope.closed or not self.paint:
            return
        found = {
            w: b
            for w, b in _find(self.reg, self.target, self.window_id)
            if self.when == "always" or _welcome(b[1]) == (self.when == "welcome")
        }
        for w, (binding, canvas) in list(self.items.items()):
            if found.get(w) != binding or not _alive(canvas):
                self.detach(w)
        for w, binding in found.items():
            if w not in self.items:
                canvas = _Overlay(w, self) if self.layer == "overlay" else w
                self.items[w] = (binding, canvas)
                w.installEventFilter(self)
                if canvas is not w:
                    canvas.show()
                w.update()
        if self.fps and any(self.running(w) for w in self.items):
            if not self.frames.isActive():
                self.frames.start(round(1000 / self.fps))
        else:
            self.frames.stop()

    def running(self, w):
        return (
            _alive(w)
            and w.isVisible()
            and not w.window().isMinimized()
            and (not self.pause or w.window().isActiveWindow())
        )

    def update(self, rect=None):
        for w, (_, canvas) in self.items.items():
            if _alive(canvas) and (self.sender() is not self.frames or self.running(w)):
                canvas.update() if rect is None else canvas.update(rect)

    def eventFilter(self, w, event):
        if w in self.items:
            _, canvas = self.items[w]
            if canvas is w and event.type() == QEvent.Paint:
                return self.draw(w, w, event)
            if canvas is not w and event.type() == QEvent.Resize and _alive(canvas):
                canvas.setGeometry(w.rect())
        return False

    def draw(self, w, canvas, event):
        if not self.paint or self.scope.closed or w not in self.items:
            return False
        binding = self.items[w][0]
        if not _alive(binding[1]):
            return False
        started = monotonic()
        painter = QPainter(canvas)
        try:
            ctx = _state(w, binding)
            ctx.update(
                rect=w.rect(),
                dirty=event.region(),
                cursor=w.mapFromGlobal(QCursor.pos()),
                elapsed=monotonic() - self.start,
            )
            return self.paint(painter, ctx) is not False
        except Exception:
            logger.exception("停止异常的 UI 绘制 {} / {}", self.scope.plugin, self.target)
            self.paint = None
            self.frames.stop()
            self.scan.stop()
            self.release()
            return False
        finally:
            painter.end()
            self.count += 1
            self.cost += monotonic() - started

    def detach(self, w):
        _, canvas = self.items.pop(w)
        if _alive(w):
            w.removeEventFilter(self)
            w.update()
        if canvas is not w and _alive(canvas):
            canvas.hide()
            canvas.deleteLater()

    def close(self):
        self.scan.stop()
        self.frames.stop()
        self.paint = None
        for w in list(self.items):
            self.detach(w)
        self.deleteLater()


def surfaces(host, ctx):
    def invoke(
        action,
        *,
        target="",
        window_id="",
        entry_id="",
        paint=None,
        layer="overlay",
        fps=0,
        pause=True,
        when="always",
        rect=None,
    ):
        from ..ui_plugin_registry import UIPluginRegistry
        from .ui_entry import _SlotHost

        _ui_thread()
        injected = isinstance(host, _SlotHost) and host.plugin == ctx.plugin
        reg = host.registry if injected else UIPluginRegistry.get_instance()
        if (injected and host.views is not None) or ctx.plugin in reg._native_views or ctx.plugin in reg._isolated_ui:
            raise PermissionError("隔离视图不能接管桌面绘制")
        if action == "list":
            return [
                {"id": k, "description": v, "layers": ["overlay", "replace"] if k in _REPLACE else ["overlay"]}
                for k, v in _TARGETS.items()
            ]
        if not ctx.plugin or ctx.scope is None or ctx.scope.closed:
            raise PermissionError("需要有效的插件 UI 作用域")
        if not isinstance(window_id, str) or not isinstance(target, str):
            raise TypeError("window_id 和 target 需要字符串")
        if target and target not in _TARGETS:
            raise ValueError(f"未知界面目标 {target}")
        if action in ("snapshot", "resolve"):
            return [
                dict(_state(w, b), widget=w) if action == "resolve" else _state(w, b)
                for w, b in _find(reg, target, window_id)
            ]
        index = reg.__dict__.setdefault("_surface_handles", {})
        if action == "stats":
            return [
                dict(
                    entry_id=name,
                    target=item.target,
                    layer=item.layer,
                    fps=item.fps,
                    matched=len(item.items),
                    paints=item.count,
                    paint_ms=round(item.cost * 1000, 3),
                    age=round(monotonic() - item.start, 3),
                )
                for (plugin, name), item in index.items()
                if plugin == ctx.plugin and item.scope is ctx.scope
            ]
        if not isinstance(entry_id, str) or not entry_id.strip():
            raise ValueError("需要非空 entry_id")
        key = ctx.plugin, entry_id
        current = index.get(key)
        if action in ("update", "unregister"):
            if current is None or current.scope is not ctx.scope:
                return False
            if action == "unregister":
                current.release()
            else:
                if rect is not None and not isinstance(rect, (QRect, QRegion)):
                    raise TypeError("rect 需要 QRect 或 QRegion")
                current.update(rect)
            return True
        if action != "register" or not target or layer not in ("overlay", "replace"):
            raise ValueError("需要 register、有效目标与绘制层")
        if (
            not callable(paint)
            or inspect.iscoroutinefunction(paint)
            or type(fps) is not int
            or not 0 <= fps <= 60
            or type(pause) is not bool
        ):
            raise ValueError("需要同步 paint、0 到 60 的整数帧率和布尔 pause")
        if current is not None:
            raise ValueError("本插件已登记此 entry_id")
        if layer == "replace":
            if target not in _REPLACE:
                raise ValueError("此目标仅支持 overlay")
            if any(
                d.layer == "replace"
                and d.target == target
                and (not window_id or not d.window_id or window_id == d.window_id)
                for d in index.values()
            ):
                raise ValueError("此目标已有绘制插件")
        if when not in ("always", "welcome", "conversation"):
            raise ValueError("when 需要 always、welcome 或 conversation")
        item = _Decoration(reg, ctx.scope, target, window_id, paint, layer, fps, pause, when)

        def detach():
            if index.get(key) is item:
                del index[key]
                item.close()

        index[key] = item
        try:
            item.release = ctx.scope.on_dispose(lambda: _main(detach))
            item.sync()
            item.scan.start(350)
        except BaseException:
            detach()
            raise
        return True

    return invoke
