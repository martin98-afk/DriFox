"""存量 QWidget 的字段迁移、自动识别和局部替换。"""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Callable
from copy import deepcopy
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
    aliases: tuple[tuple[str, str], ...]


def bind_live_widget(owner, name, *, rebuild_on=("__init__",), connect=None, aliases=None):
    """登记一个由 owner.name 单独持有的控件。可选 connect(owner, widget) 只连接该实例的信号。"""
    widget = vars(owner)[name]
    if not isinstance(widget, QWidget) or "_live_binding" in vars(widget):
        raise ValueError(f"{name} 必须是未登记的控件")
    children = tuple((aliases or {}).items())
    for attr, child in children:
        if vars(owner)[attr] is not vars(widget)[child]:
            raise ValueError(f"{attr} 未指向该控件的子对象")
    widget._live_binding = _Binding(ref(owner), name, tuple(rebuild_on), connect, children)
    if connect is not None:
        connect(owner, widget)


def binding_for(widget):
    """显式登记优先。按父链查找唯一持有者，自动接入声明了状态交接协议的叶控件。"""
    fields = vars(widget)
    if fields.get("_live_retired"):
        return None
    if binding := fields.get("_live_binding"):
        return binding
    cls = type(widget)
    if not callable(getattr(cls, "export_live_state", None)) or not callable(getattr(cls, "restore_live_state", None)):
        return None
    parent = widget.parentWidget()
    if parent is None or parent.layout() is None or parent.layout().indexOf(widget) < 0:
        return None
    owner = parent
    found = None
    while owner is not None:
        for name, value in vars(owner).items():
            if value is widget:
                if found is not None:
                    return None
                found = _Binding(ref(owner), name, ("__init__",), None, ())
        owner = owner.parentWidget()
    return found


def _writes(node):
    """定时器自动迁移只接受一次写入，避免把分支中的重复声明误认为独立资源。"""
    return Counter(
        field.attr for field in ast.walk(node)
        if isinstance(field, ast.Attribute) and isinstance(field.value, ast.Name)
        and field.value.id == "self" and isinstance(field.ctx, (ast.Store, ast.Del))
    )


def instance_plan(changes):
    from drifox_zero.live_instances import instance_plan as plan

    return plan(changes)


def seed_fields(widget, defaults, undo):
    from drifox_zero.live_instances import seed_fields as seed

    seed(widget, defaults, undo)


def _discard(widget):
    if not sip.isdeleted(widget):
        widget._live_retired = True
        try:
            if callable(retire := getattr(widget, "retire_live", None)):
                retire()
        finally:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()


def validate_widget(widget):
    validate = getattr(widget, "validate_live_update", None)
    if validate is not None and validate() is not True:
        raise ValueError(f"{type(widget).__name__} 未通过界面状态检查")


def _replace(widget, binding, undo, *, replacement=None):
    owner = binding.owner()
    parent = widget.parentWidget()
    layout = parent.layout() if parent is not None else None
    if owner is None or vars(owner).get(binding.name) is not widget or layout is None:
        raise RuntimeError(f"控件 {binding.name} 的归属或布局已改变")
    index = layout.indexOf(widget)
    if index < 0:
        raise RuntimeError(f"控件 {binding.name} 不是当前布局的直接成员")
    for attr, child in binding.aliases:
        if vars(owner)[attr] is not vars(widget)[child]:
            raise RuntimeError(f"控件引用 {attr} 已改变")
    state = deepcopy(widget.export_live_state())
    visible = not widget.isHidden()
    focused = widget.window().focusWidget() is widget
    previous = widget.previousInFocusChain()
    original = set(parent.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly))
    factory = replacement if replacement is not None else type(widget)
    try:
        candidate = factory(parent)
    except BaseException:
        # Qt 父对象可能仍持有构造中途失败的半成品。
        for child in parent.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly):
            if child not in original and isinstance(child, factory):
                _discard(child)
        raise
    undo.callback(_discard, candidate)
    candidate.hide()
    candidate._live_binding = binding
    # 热新增控件的展示参数和外部连接来自布局源码。状态恢复期间不能触发业务槽。
    setup = vars(widget).get("_live_setup")
    if setup is not None:
        from .live_layout import setup_inserted

        setup_inserted(candidate, *setup)
    if candidate.restore_live_state(state) is not True:
        raise ValueError(f"控件 {binding.name} 未接受旧状态")
    if widget.testAttribute(Qt.WidgetAttribute.WA_ForceDisabled):
        candidate.setEnabled(False)
    validate_widget(candidate)
    if setup is not None:
        from .live_layout import connect_inserted

        connect_inserted(owner, candidate)
        insertions = vars(owner).get("_live_insertions", {})
        token = next((key for key, value in insertions.items() if value is widget), None)
        if token is None:
            raise RuntimeError("动态控件已脱离原布局")
        undo.callback(insertions.__setitem__, token, widget)
        insertions[token] = candidate
    if binding.connect:
        binding.connect(owner, candidate)
    if layout.indexOf(widget) != index or candidate.parentWidget() is not parent:
        raise RuntimeError("迁移期间控件布局已改变")
    if layout.replaceWidget(widget, candidate, Qt.FindChildOption.FindDirectChildrenOnly) is None:
        raise RuntimeError("无法在原布局中替换控件")

    def rollback():
        if not sip.isdeleted(layout) and not sip.isdeleted(widget):
            layout.replaceWidget(candidate, widget, Qt.FindChildOption.FindDirectChildrenOnly)
        setattr(owner, binding.name, widget)

    def commit():
        # 事务内旧控件一直可见，避免 hideEvent 提前清空动画、输入或焦点。
        _discard(widget)
        if not sip.isdeleted(candidate):
            if not sip.isdeleted(previous) and previous.window() is candidate.window() and previous is not candidate:
                QWidget.setTabOrder(previous, candidate)
            candidate.setVisible(visible)
            if focused and visible:
                candidate.setFocus(Qt.FocusReason.OtherFocusReason)

    undo.callback(rollback)
    setattr(owner, binding.name, candidate)
    for attr, child in binding.aliases:
        undo.callback(setattr, owner, attr, vars(owner)[attr])
        setattr(owner, attr, vars(candidate)[child])
    from drifox_zero.live_instances import count

    undo.after_commit(commit)
    count(undo, "instances_rebuilt")


def rebuild_widget(widget, undo):
    """显式重建，和文件热更使用相同的候选检查及回收边界。"""
    binding = binding_for(widget)
    if not binding or vars(widget).get("_live_retired"):
        raise ValueError("控件未登记或已退役")
    _replace(widget, binding, undo)
    return vars(binding.owner())[binding.name]


def migrate(widget, changes, changed, undo, timer_plans=None):
    """返回 True 表示原实例已交给替换事务，不可继续回放它的展示属性。"""
    from drifox_zero.live_instances import MigrationError

    fields = vars(widget)
    if fields.get("_live_retired"):
        return True
    binding = binding_for(widget)
    for change in changes:
        previous = getattr(change, "previous_type", None)
        if previous is None:
            continue
        replacement = vars(change.module)[change.name]
        if (type(widget) is not previous or not binding or not isinstance(replacement, type)
                or not issubclass(replacement, QWidget)):
            raise MigrationError(change, "rebuild_required")
        try:
            _replace(widget, binding, undo, replacement=replacement)
        except Exception as exc:
            raise MigrationError(change, "rebuild_failed") from exc
        return True
    if binding and changed.intersection(binding.rebuild_on):
        _replace(widget, binding, undo)
        return True
    migrate_live = getattr(widget, "migrate_live", None)
    if migrate_live is not None:
        if migrate_live(changes=tuple(changes), undo=undo) is not True:
            raise MigrationError(changes[0], "migration_rejected")
    elif "__init__" in changed and not hasattr(widget, "refresh_live"):
        from .live_timers import migrate_timers

        migrate_timers(widget, changes, undo, timer_plans)
    return False
