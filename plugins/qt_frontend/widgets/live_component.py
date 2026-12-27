"""存量 QWidget 的字段迁移和明确登记的局部替换。"""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from weakref import ref

from PyQt5 import sip
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QWidget


@dataclass(frozen=True)
class _Binding:
    owner: ref
    name: str
    rebuild_on: tuple[str, ...]
    connect: Callable | None


def bind_live_widget(owner, name, *, rebuild_on=("__init__",), connect=None):
    """登记一个由 owner.name 单独持有的控件。可选 connect(owner, widget) 只连接该实例的信号。"""
    widget = vars(owner)[name]
    if not isinstance(widget, QWidget) or "_live_binding" in vars(widget):
        raise ValueError(f"{name} 必须是未登记的控件")
    widget._live_binding = _Binding(ref(owner), name, tuple(rebuild_on), connect)
    if connect is not None:
        connect(owner, widget)


def _writes(node):
    return Counter(
        field.attr
        for field in ast.walk(node)
        if isinstance(field, ast.Attribute)
        and isinstance(field.value, ast.Name)
        and field.value.id == "self"
        and isinstance(field.ctx, (ast.Store, ast.Del))
    )


def instance_plan(changes):
    """仅接纳构造器正文中无条件、唯一赋值的新增字面量。其余初始化只由受管控件重建。"""
    defaults, changed = {}, set()
    for change in changes:
        changed.add(change.name)
        if change.name != "__init__" or not all(isinstance(n, ast.FunctionDef) for n in (change.before, change.after)):
            continue
        previous = _writes(change.before)
        writes = _writes(change.after)
        rest = []
        for stmt in change.after.body:
            rest.append(stmt)
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                target = stmt.targets[0]
            elif isinstance(stmt, ast.AnnAssign):
                target = stmt.target
            else:
                continue
            if not (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self"):
                continue
            field = target.attr
            if previous[field] or writes[field] != 1 or field.startswith(("__", "_live_")) or stmt.value is None:
                continue
            if any(isinstance(expr, ast.Call) for expr in ast.walk(stmt.value)):
                continue
            try:
                ast.literal_eval(stmt.value)
            except (TypeError, ValueError, SyntaxError, RecursionError):
                continue
            defaults[field] = stmt.value
            rest.pop()
        if len(rest) == len(change.before.body) and all(
            ast.compare(a, b) for a, b in zip(rest, change.before.body)
        ) and ast.compare(change.before.args, change.after.args):
            changed.discard("__init__")
    return defaults, changed


def _discard(widget):
    if not sip.isdeleted(widget):
        widget._live_retired = True
        widget.hide()
        widget.setParent(None)
        widget.deleteLater()


def validate_widget(widget):
    validate = getattr(widget, "validate_live_update", None)
    if validate is not None and validate() is not True:
        raise ValueError(f"{type(widget).__name__} 未通过界面状态检查")


def _replace(widget, binding, undo):
    owner = binding.owner()
    parent = widget.parentWidget()
    layout = parent.layout() if parent is not None else None
    if owner is None or vars(owner).get(binding.name) is not widget or layout is None:
        raise RuntimeError(f"控件 {binding.name} 的归属或布局已改变")
    index = layout.indexOf(widget)
    if index < 0:
        raise RuntimeError(f"控件 {binding.name} 不是当前布局的直接成员")
    state = widget.export_live_state()
    visible, focused = not widget.isHidden(), widget.hasFocus()
    original = set(parent.findChildren(QWidget, options=Qt.FindDirectChildrenOnly))
    try:
        candidate = type(widget)(parent)
    except BaseException:
        # Qt 父对象可能仍持有构造中途失败的半成品。
        for child in parent.findChildren(QWidget, options=Qt.FindDirectChildrenOnly):
            if child not in original and isinstance(child, type(widget)):
                _discard(child)
        raise
    undo.callback(_discard, candidate)
    candidate.hide()
    candidate._live_binding = binding
    if candidate.restore_live_state(state) is not True:
        raise ValueError(f"控件 {binding.name} 未接受旧状态")
    validate_widget(candidate)
    if binding.connect:
        binding.connect(owner, candidate)
    if layout.indexOf(widget) != index or candidate.parentWidget() is not parent:
        raise RuntimeError("迁移期间控件布局已改变")
    if layout.replaceWidget(widget, candidate, Qt.FindDirectChildrenOnly) is None:
        raise RuntimeError("无法在原布局中替换控件")

    def rollback():
        if not sip.isdeleted(layout) and not sip.isdeleted(widget):
            layout.replaceWidget(candidate, widget, Qt.FindDirectChildrenOnly)
        setattr(owner, binding.name, widget)

    def commit():
        # 事务内旧控件一直可见，避免 hideEvent 提前清空动画、输入或焦点。
        _discard(widget)
        if not sip.isdeleted(candidate):
            candidate.setVisible(visible)
            if focused and visible:
                candidate.setFocus(Qt.OtherFocusReason)

    undo.callback(rollback)
    setattr(owner, binding.name, candidate)
    undo.after_commit(commit)


def migrate(widget, changes, plan, undo):
    """返回 True 表示原实例已交给替换事务，不可继续回放它的展示属性。"""
    defaults, changed = plan
    fields = vars(widget)
    if fields.get("_live_retired"):
        return True
    binding = fields.get("_live_binding")
    if binding and changed.intersection(binding.rebuild_on):
        _replace(widget, binding, undo)
        return True
    for name, value in defaults.items():
        if name in fields or any(name in vars(cls) for cls in type(widget).__mro__):
            continue
        undo.callback(fields.pop, name, None)
        fields[name] = ast.literal_eval(value)
    migrate_live = getattr(widget, "migrate_live", None)
    if migrate_live is not None:
        if migrate_live(changes=tuple(changes), undo=undo) is not True:
            raise ValueError(f"{type(widget).__name__} 未接受实例迁移")
    return False
