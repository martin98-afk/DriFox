"""只持有原生布局的可逆差异。无源码求值，也不把控件正文或宿主引用传给工具。"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from contextlib import ExitStack
from copy import deepcopy

from PyQt5 import sip
from PyQt5.QtCore import QEvent, QObject, QPoint, Qt
from PyQt5.QtGui import QColor, QKeySequence
from PyQt5.QtWidgets import (
    QAbstractButton,
    QApplication,
    QBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QShortcut,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)


def _alive(obj):
    return obj is not None and not sip.isdeleted(obj)


def _drop(widget):
    if _alive(widget):
        try:
            if callable(retire := getattr(widget, "retire_live", None)):
                retire()
        except Exception:
            logging.getLogger(__name__).exception("原生插件组件清理失败，继续归还布局")
        finally:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()


def _number(val, low=0, high=4096):
    if type(val) is not int or not low <= val <= high:
        raise ValueError(f"需要 {low} 至 {high} 的整数")
    return val


def _box(widget):
    layout = widget.layout()
    if not isinstance(layout, QBoxLayout):
        raise ValueError("目标没有横排或竖排布局，可使用浮层或选择父容器")
    return layout


def _source(widget):
    """Qt 有嵌套布局时，parentWidget().layout() 并非直接持有者。"""
    pending = [_box(widget.parentWidget())]
    while pending:
        box = pending.pop()
        index = box.indexOf(widget)
        if index >= 0:
            return box, index
        for i in range(box.count()):
            item = box.itemAt(i)
            if item is not None and isinstance(child := item.layout(), QBoxLayout):
                pending.append(child)
    raise ValueError("目标不在可恢复的盒布局中")


class _Cover(QObject):
    def __init__(self, layer, target, margin):
        super().__init__(layer)
        self.layer, self.margin = layer, margin
        # 原生窗口会在缩放时把标题栏提到最前。只跟踪同级标题栏，保留弹窗自身的层级。
        bar = getattr(target, "titleBar", None)
        self.bar = bar if isinstance(bar, QWidget) and bar.parentWidget() is target else None
        if self.bar is not None:
            self.bar.installEventFilter(self)
        target.installEventFilter(self)
        self.fit(target)

    def fit(self, target):
        self.layer.setGeometry(target.rect().adjusted(0, self.margin, 0, 0))

    def eventFilter(self, a0, a1):
        obj, event = a0, a1
        if event is None or not _alive(self.layer):
            return False
        if obj is self.bar:
            if event.type() == QEvent.Type.ZOrderChange:
                self.layer.raise_()
        elif event.type() == QEvent.Type.Resize:
            self.fit(obj)
        return False

    def stop(self, target):
        if _alive(target) and _alive(self):
            target.removeEventFilter(self)
        if self.bar is not None and _alive(self.bar) and _alive(self):
            self.bar.removeEventFilter(self)
        self.bar = None


def _insert(layout, index, w, stretch=0, align=Qt.Alignment()):
    if not _alive(w):
        return
    if not _alive(layout):
        return
    layout.insertWidget(index, w, stretch, align)


def _restore_place(w, src, index, stretch, align, hidden, focused):
    if _alive(w) and _alive(src):
        _insert(src, index, w, stretch, align)
        w.setVisible(not hidden)
        if _alive(focused):
            focused.setFocus()


def _position(w, target, step, undo):
    mode = step.get("place", "inside")
    if mode == "cover":
        if step["op"] != "add":
            raise ValueError("请新建容器后再迁入现有控件")
        cover = _Cover(w, target, _number(step.get("top", 0), 0, 512))
        undo.callback(cover.stop, target)
        w.raise_()
    elif mode == "float":
        # 浮层只拥有控件自己的命中范围，不使用铺满桌面的鼠标拦截层。
        w.setParent(target)
        w.adjustSize()
        if "x" in step or "y" in step:
            w.move(_number(step.get("x", 0)), _number(step.get("y", 0)))
        w.raise_()
    elif mode in ("before", "after"):
        layout, index = _source(target)
        _insert(layout, index + (mode == "after"), w, _number(step.get("stretch", 0)))
    elif mode == "inside":
        layout = _box(target)
        _insert(layout, _number(step.get("index", -1), -1), w, _number(step.get("stretch", 0)))
    else:
        raise ValueError("不支持的位置")
    w.show()


def _restore(widget, method, *args):
    if _alive(widget):
        getattr(widget, method)(*args)


def _style(widget, attrs, undo):
    if not isinstance(attrs, dict):
        raise ValueError("样式需要对象")
    css = []
    for key, value in attrs.items():
        if key in {"color", "background"}:
            if not isinstance(value, str) or not re.fullmatch("#[0-9a-fA-F]{6}", value):
                raise ValueError("颜色需要 #RRGGBB")
            css.append(f"{key}: {QColor(value).name()}")
        elif key in {"radius", "font", "padding"}:
            attr = {"radius": "border-radius", "font": "font-size", "padding": "padding"}[key]
            css.append(f"{attr}: {_number(value, 1 if key == 'font' else 0, 180)}px")
        elif key == "hidden" and type(value) is bool:
            undo.callback(_restore, widget, "setHidden", widget.isHidden())
            widget.setHidden(value)
        elif key in {"width", "height"}:
            undo.callback(_restore, widget, "setMaximumSize", widget.maximumSize())
            undo.callback(_restore, widget, "setMinimumSize", widget.minimumSize())
            (widget.setFixedWidth if key == "width" else widget.setFixedHeight)(_number(value, 1))
        elif key == "spacing":
            box = _box(widget)
            undo.callback(_restore, box, "setSpacing", box.spacing())
            box.setSpacing(_number(value, 0, 256))
        elif key == "direction":
            box = _box(widget)
            undo.callback(_restore, box, "setDirection", box.direction())
            box.setDirection(
                {
                    "row": QBoxLayout.Direction.LeftToRight,
                    "column": QBoxLayout.Direction.TopToBottom,
                    "reverse-row": QBoxLayout.Direction.RightToLeft,
                    "reverse-column": QBoxLayout.Direction.BottomToTop,
                }[value]
            )
        else:
            raise ValueError(f"未知样式 {key}")
    if css:
        old = widget.styleSheet()
        undo.callback(_restore, widget, "setStyleSheet", old)
        # 只影响当前对象。用已有属性选择器时无需改 objectName。
        tag = "drifoxStudioStyle"
        undo.callback(_restore, widget, "setProperty", tag, widget.property(tag))
        token = str(id(widget))
        widget.setProperty(tag, token)
        prefix = old if "{" in old or not old else f'*[{tag}="{token}"] {{ {old} }}'
        widget.setStyleSheet(prefix + f'\n*[{tag}="{token}"] {{ {"; ".join(css)}; }}')


def _panel(parent, vertical):
    node = QWidget(parent)
    node.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    layout = (QVBoxLayout if vertical else QHBoxLayout)(node)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(6)
    return node


def _label(parent, options):
    label = QLabel(parent)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(str(options.get("text", "标签"))[:256])
    return label


class Scene:
    def __init__(self, desktop, current, registry):
        self.desktop = desktop
        self.current = current
        self.registry = registry
        self.batches = []
        self.back = []
        self.owned = {}
        self._floating = set()
        self._parked = None
        self.token = object()
        self.exit_key = None
        self.on_exit: Callable[[], None] | None = None
        self.advance_revision()
        self.error = ""
        self.factories = {
            "label": _label,
            "row": lambda p, o: _panel(p, False),
            "column": lambda p, o: _panel(p, True),
            "button": self._button,
        }

    def advance_revision(self):
        # Qt application lives across UI/plugin source reloads and window reconstruction.
        # Never reuse a stale tool revision, and keep the value lossless for JS/JSON callers.
        app = QApplication.instance()
        key = "_drifox_desktop_studio_revision"
        previous = app.property(key)
        previous = 0 if previous is None else previous
        if type(previous) is not int or not 0 <= previous < (1 << 53) - 1:
            raise RuntimeError("界面版本计数器不可用")
        self.revision = previous + 1
        app.setProperty(key, self.revision)

    def _button(self, parent, options):
        target = self.nodes().get(options.get("focus", ""))
        if target is None:
            raise ValueError("按钮需要指定可聚焦目标 focus")
        button = QPushButton(str(options.get("text", "定位"))[:80], parent)
        button.clicked.connect(lambda: target.setFocus() if _alive(target) else None)
        return button

    def nodes(self):
        # 只遍历原生子控件，不调用动态属性。跳过编辑器、独立弹窗和其他会话。
        root, chat = self.desktop, self.current()
        result = {"desktop": root}
        if _alive(chat):
            result["chat"] = chat
        named = {w: key for key, w in self.owned.items() if _alive(w)}
        counts = {}
        pending = [root]
        while pending:
            parent = pending.pop()
            for w in parent.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
                if w.isWindow() or (chat is not None and type(w) is type(chat) and w is not chat):
                    continue
                if w in named:
                    result[named[w]] = w
                    if type(w) is QWidget:
                        pending.append(w)
                    continue
                if getattr(w, "_studio_added_by", None) is not None:
                    continue
                name = w.objectName()
                cls = type(w).__name__
                key = "#" + name if re.fullmatch("[a-zA-Z_][A-Za-z_0-9-]{0,47}", name) else cls
                counts[key] = counts.get(key, 0) + 1
                if w is not chat:
                    result[key if key.startswith("#") and counts[key] == 1 else f"{key}:{counts[key]}"] = w
                pending.append(w)
        return result

    def inspect(self, query="", offset=0):
        nodes = self.nodes()
        reverse = {v: k for k, v in nodes.items()}
        items = []
        for key, w in nodes.items():
            kind = type(w).__name__
            if query.lower() not in (key + " " + kind).lower():
                continue
            point = w.mapTo(self.desktop, QPoint()) if w is not self.desktop else QPoint()
            items.append(
                dict(
                    id=key,
                    type=kind,
                    parent=reverse.get(w.parentWidget()),
                    visible=w.isVisible(),
                    movable=w.property("drifoxMovable") is True or isinstance(w, (QLabel, QAbstractButton)),
                    box=isinstance(w.layout(), QBoxLayout),
                    rect=[point.x(), point.y(), w.width(), w.height()],
                )
            )
        return dict(
            self.status(),
            count=len(items),
            nodes=items[offset : offset + 60],
            kinds=list(self.factories) + [k for k in self.registry.list_ui_module_ids() if k.startswith("studio.")],
        )

    def status(self):
        return dict(revision=self.revision, groups=len(self.batches), added=list(self.owned), error=self.error)

    def _claim(self, widget, undo, attr="_studio_modified_by"):
        owner = getattr(widget, attr, None)
        if owner is self.token:
            return
        if owner is not None:
            raise ValueError("该控件已由其他布局接管")
        setattr(widget, attr, self.token)
        undo.callback(delattr, widget, attr)

    def _retire_owned(self, key, widget):
        if self._parked is None:
            _drop(widget)
        elif _alive(widget):
            # 暂存本代控件，不调用 retire_live、不换代信号或销毁自定义状态。
            widget.hide()
            widget.setParent(None)
            self._parked[key] = widget

    def park(self):
        """仅用于同一 Qt 事件轮的候选布局试载；还回宿主控件并保留本代实例。"""
        if self._parked is not None:
            raise RuntimeError("布局已在试载")
        groups, redo = self.plan(), self.back.copy()
        focused = self.desktop.focusWidget()
        self._parked = {}
        try:
            self.clear()
        except BaseException:
            self.discard_parked()
            raise
        self.back.clear()

        def revive():
            if self._parked is None:
                raise RuntimeError("旧布局已退役")
            try:
                for group in groups:
                    self.apply(group, replay=True)
                if self._parked:
                    raise RuntimeError("旧布局存在未恢复的控件")
                self.back = redo
                if _alive(focused):
                    focused.setFocus()
            except BaseException:
                try:
                    self.clear()
                finally:
                    self.discard_parked()
                raise
            self._parked = None

        return revive

    def discard_parked(self):
        if self._parked is not None:
            parked, self._parked = self._parked, None
            for widget in parked.values():
                _drop(widget)

    def step(self, step, nodes, undo):
        focus = None
        op = step["op"]
        target = nodes.get(step["target"])
        if not _alive(target):
            raise ValueError("目标已变化，请重新查询当前界面")
        if op == "style":
            if target is self.desktop and set(step["style"]) & {"hidden", "width", "height", "direction"}:
                raise ValueError("请保留系统窗口的恢复入口")
            self._claim(target, undo)
            _style(target, step["style"], undo)
            return
        if isinstance(target, (QSplitter, QStackedWidget)) and step.get("place") in ("cover", "float"):
            raise ValueError("请在分隔器或页栈的内容区域放置浮层")
        if op == "move":
            w = nodes.get(step["id"])
            if not _alive(w):
                raise ValueError("原控件不可用或已被其他布局接管")
            self._claim(w, undo)
            parent = w.parentWidget()
            if (
                not parent
                or w is self.desktop
                or w is self.current()
                or w is target
                or w.isAncestorOf(target)
                or not (
                    isinstance(w, (QLabel, QAbstractButton))
                    or w in self.owned.values()
                    or (
                        w.property("drifoxMovable") is True
                        and target in self.owned.values()
                        and step.get("place", "inside") == "inside"
                    )
                )
            ):
                raise ValueError("请选择独立按钮、标签或把会话内的布局组件移入新容器，不能形成环")
            origin, index = _source(w)
            item = origin.itemAt(index)
            if item is None:
                raise ValueError("原位置已失效")
            focus = self.desktop.focusWidget()
            if focus is not w and (focus is None or not w.isAncestorOf(focus)):
                focus = None
            undo.callback(
                _restore_place,
                w,
                origin,
                index,
                origin.stretch(index),
                item.alignment(),
                w.isHidden(),
                focus,
            )
            origin.removeWidget(w)
        elif op == "add":
            key, kind = step["id"], step["kind"]
            if not re.fullmatch("[a-zA-Z][A-Za-z_0-9-]{0,35}", key) or key in nodes:
                raise ValueError("请使用唯一的英文字母开头的控件 ID")
            options = step.get("options", {})
            factory = self.registry.get_ui_module(kind) if kind.startswith("studio.") else self.factories.get(kind)
            if not callable(factory) or not isinstance(options, dict):
                raise ValueError("组件不存在或参数无效")
            parent = target.parentWidget() if step.get("place") in ("before", "after") else target
            if parent is None:
                raise ValueError("没有可用父控件")
            if step.get("place") == "cover":
                self._claim(self.desktop, undo, "_studio_cover_by")
            if self._parked is not None:
                w = self._parked.get(key)
                if not _alive(w):
                    raise RuntimeError("暂存控件已销毁或缺失")
                w.setParent(parent)
                del self._parked[key]
            else:
                children = set(parent.children())
                try:
                    w = factory(parent, deepcopy(options))
                    if not isinstance(w, QWidget) or w.parentWidget() is not parent or w in children or w.isWindow():
                        raise ValueError("工厂需要返回直属的新 QWidget")
                except BaseException:
                    for child in parent.children():
                        if child not in children and isinstance(child, QWidget):
                            _drop(child)
                    raise
            undo.callback(self._retire_owned, key, w)
            self._claim(w, undo, "_studio_added_by")
            self.owned[key] = nodes[key] = w
            undo.callback(self.owned.pop, key, None)
            if step.get("place") == "float" and kind in {"label", "button", "row", "column"}:
                self._floating.add(w)
                undo.callback(self._floating.discard, w)
        else:
            raise ValueError("请选择 add、move 或 style")
        _position(w, target, step, undo)
        if focus is not None and _alive(focus):
            focus.setFocus()
        if step.get("place") == "cover" and self.exit_key is None:
            self.exit_key = QShortcut(QKeySequence("Ctrl+Alt+0"), self.desktop)
            self.exit_key.activated.connect(self.on_exit or self.clear)
            undo.callback(self._release_shortcut)
        if "style" in step:
            _style(w, step["style"], undo)

    def _release_shortcut(self):
        if self.exit_key is not None and _alive(self.exit_key):
            self.exit_key.setEnabled(False)
            self.exit_key.deleteLater()
        self.exit_key = None

    def _fit_floating(self):
        # 浮层没有父布局代为调整尺寸。字号、内边距和子项都就位后再测量，
        # 固定宽高仍由 Qt 的最小/最大尺寸约束，插件自绘控件保留自己的尺寸。
        for widget in self._floating:
            if _alive(widget):
                widget.adjustSize()

    def apply(self, steps, *, replay=False):
        if not isinstance(steps, list) or not steps or sum(len(s) for s, _ in self.batches) + len(steps) > 128:
            raise ValueError("请提交非空操作，当前方案最多 128 项")
        nodes = self.nodes()
        with ExitStack() as undo:
            undo.callback(self._fit_floating)
            for step in steps:
                self.step(step, nodes, undo)
            self._fit_floating()
            self.batches.append((deepcopy(steps), undo.pop_all()))
        if not replay:
            self.back.clear()
        self.advance_revision()
        self.error = ""

    def undo(self):
        if self.batches:
            steps, undo = self.batches.pop()
            undo.close()
            self.back.append(steps)
            self.advance_revision()

    def redo(self):
        if self.back:
            self.apply(self.back[-1], replay=True)
            self.back.pop()

    def clear(self):
        while self.batches:
            self.undo()

    def plan(self):
        return [s for s, _ in self.batches]

    def resume(self, groups):
        if not groups:
            return
        try:
            for group in groups:
                self.apply(group, replay=True)
        except Exception as exc:
            self.clear()
            self.error = str(exc)
            self.back.clear()

    def suspend(self):
        groups, redo = self.plan(), self.back.copy()
        self.clear()
        self.back.clear()

        def restore():
            self.resume(groups)
            self.back = redo

        return restore
