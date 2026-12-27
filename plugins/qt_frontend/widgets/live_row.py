"""只重排一行 UI。已有控件保留身份，行内临时创建的控件随上一版布局退役。"""

from __future__ import annotations

from dataclasses import dataclass
from types import FunctionType, MethodType

from PyQt5 import sip
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QBoxLayout, QWidget


def _children(parent):
    return set(parent.findChildren(QWidget, options=Qt.FindDirectChildrenOnly))


def _widgets(layout):
    return {w for i in range(layout.count()) if (w := layout.itemAt(i).widget()) is not None}


def _retire(widgets):
    for widget in widgets:
        if not sip.isdeleted(widget):
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()


def _take_items(layout):
    # takeAt 不会销毁控件。Qt 布局项自身的 alignment 保留，stretch 由 QBoxLayout 单独保存。
    return [(layout.stretch(0), layout.takeAt(0)) for _ in range(layout.count())]


@dataclass
class _Row:
    layout: QBoxLayout
    render: MethodType
    owned: set[QWidget]

    def refresh(self, host, undo):
        layout = self.layout
        if sip.isdeleted(layout):
            return
        parent = layout.parentWidget()
        if parent is None:
            return
        original = _children(parent)
        created = set()
        previous = self.owned & original
        anchors = _widgets(layout) - previous
        visible = {w for w in previous if not w.isHidden()}
        margins, spacing = layout.contentsMargins(), layout.spacing()
        alignment, direction = layout.alignment(), layout.direction()
        items = _take_items(layout)

        def restore():
            if sip.isdeleted(layout) or sip.isdeleted(parent):
                return
            _take_items(layout)
            _retire(created)
            layout.setContentsMargins(margins)
            layout.setSpacing(spacing)
            layout.setAlignment(alignment)
            layout.setDirection(direction)
            for i, (stretch, item) in enumerate(items):
                layout.addItem(item)
                layout.setStretch(i, stretch)
            for w in visible:
                if not sip.isdeleted(w):
                    w.show()
            self.owned = previous
            layout.invalidate()

        undo.callback(restore)
        # 只追踪本次排列实际创建的控件。另一个刷新回调稍后创建的兄弟控件不属于本行。
        try:
            self.render(host, layout)
        finally:
            if not sip.isdeleted(parent):
                created.update(_children(parent) - original)
        current = _widgets(layout)
        # 不能把已有的输入、按钮或其他行的控件纳入本行的销毁范围。
        if current & original != anchors:
            raise ValueError("重排行必须复用原有固定控件，且不得移入其它区域的控件")
        if created != current - anchors:
            raise ValueError("新控件须直接加入本行布局")
        self.owned = created
        for w in previous:
            w.hide()
        for w in self.owned:
            w.show()
        undo.after_commit(_retire, previous)
        layout.invalidate()


def mount_row(host, layout: QBoxLayout, render: MethodType) -> None:
    """首次用原生 Qt API 装配，之后只在对应排列方法发生改变时重新排列。"""
    parent = layout.parentWidget()
    original = _children(parent)
    render(host, layout)
    row = _Row(layout, render, _children(parent) - original)
    key = (render.__self__.module_id, render.__name__)
    vars(host).setdefault("_live_rows", {})[key] = row


def _uses(render: MethodType, names: set[str]) -> bool:
    """只读同模块函数的名称引用，覆盖排列函数、辅助方法和它们使用的全局常量。"""
    pending, visited = [render.__func__], set()
    members = vars(type(render.__self__))
    while pending:
        fn = pending.pop()
        if fn in visited:
            continue
        visited.add(fn)
        if fn.__name__ in names or names.intersection(fn.__code__.co_names):
            return True
        for key in fn.__code__.co_names:
            for helper in (members.get(key), fn.__globals__.get(key)):
                if isinstance(helper, (classmethod, staticmethod)):
                    helper = helper.__func__
                if isinstance(helper, FunctionType) and helper.__globals__ is fn.__globals__:
                    pending.append(helper)
    return False


def refresh_rows(host, module, changes, undo):
    rows = vars(host).get("_live_rows", {})
    names = {change.name for change in changes}
    for row in tuple(rows.values()):
        if row.render.__self__ is module and _uses(row.render, names):
            row.refresh(host, undo)
