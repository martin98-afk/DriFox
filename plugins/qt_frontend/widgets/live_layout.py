"""对构建方法中新插入的 Qt 控件做局部装配。绝不重跑整个构建方法。"""

from __future__ import annotations

import ast
from collections import Counter
from dataclasses import dataclass

from PyQt5 import QtWidgets, sip
from PyQt5.QtWidgets import QBoxLayout, QWidget

from .live_component import _discard, validate_widget

_BUILTINS = ("QLabel", "QPushButton", "QCheckBox", "QRadioButton", "QToolButton", "QFrame", "QWidget")
_SETTERS = {
    "setText",
    "setToolTip",
    "setObjectName",
    "setAccessibleName",
    "setAccessibleDescription",
    "setFixedSize",
    "setFixedWidth",
    "setFixedHeight",
    "setEnabled",
    "setStyleSheet",
    "setCheckable",
    "setChecked",
}


@dataclass
class _Place:
    key: str
    field: str
    layout: tuple | None
    ctor: ast.Call
    setup: list
    index: int | None
    stretch: int
    next_field: str = ""

    def signature(self):
        return (
            self.layout,
            ast.dump(self.ctor),
            tuple(map(ast.dump, self.setup)),
            self.index,
            self.stretch,
            self.next_field,
        )


def _field(expr, receiver):
    if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name) and expr.value.id == receiver:
        return expr.attr
    return ""


def _placements(method, receiver):
    from ..live_ui import _target

    if not isinstance(method, ast.FunctionDef):
        return {}
    aliases = {receiver: ()}
    calls, setup, entries, counts = {}, {}, [], Counter()
    for stmt in method.body:
        if (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1) or (
            isinstance(stmt, ast.AnnAssign) and stmt.value is not None
        ):
            var = stmt.target if isinstance(stmt, ast.AnnAssign) else stmt.targets[0]
            key = ast.unparse(var)
            if isinstance(var, ast.Name):
                aliases[var.id] = _target(stmt.value, aliases)
            if isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Name):
                calls[key] = stmt.value
            continue
        if not isinstance(stmt, ast.Expr) or not isinstance(call := stmt.value, ast.Call):
            continue
        if not isinstance(fn := call.func, ast.Attribute):
            continue
        if fn.attr not in ("addWidget", "insertWidget"):
            node = fn.value.value if fn.attr == "connect" and isinstance(fn.value, ast.Attribute) else fn.value
            if (key := ast.unparse(node)) in calls:
                setup.setdefault(key, []).append(call)
            continue
        args = list(call.args)
        index = None
        if fn.attr == "insertWidget":
            if not args or not isinstance(args[0], ast.Constant) or type(args[0].value) is not int:
                continue
            index = args[0].value
            args.pop(0)
        if not args:
            continue
        var = args.pop(0)
        layout = _target(fn.value, aliases)
        field = _field(var, receiver)
        if isinstance(var, ast.Call) and isinstance(var.func, ast.Name):
            counts[var.func.id] += 1
            key, ctor = f"inline:{var.func.id}:{counts[var.func.id]}", var
        else:
            key = ast.unparse(var)
            ctor = calls.get(key)
        stretch = args[0].value if len(args) == 1 and isinstance(args[0], ast.Constant) else -1 if args else 0
        if call.keywords or type(stretch) is not int:
            stretch = -1
        entries.append((layout, field, key, ctor, index, stretch))

    result, following = {}, {}
    for layout, field, key, ctor, index, stretch in reversed(entries):
        if ctor is not None:
            result[key] = _Place(
                key, field, layout, ctor, setup.get(key, []), index, stretch, following.get(layout, "")
            )
        if field:
            following[layout] = field
    return dict(reversed(result.items()))


def _layout(host, path):
    value = host
    for part in path or ():
        value = value.layout() if part == "layout()" and isinstance(value, QWidget) else vars(value).get(part)
        if value is None:
            break
    if not isinstance(value, QBoxLayout) or sip.isdeleted(value) or value.parentWidget() is None:
        raise ValueError("新增控件需要可定位的水平或垂直布局")
    return value


def setup_inserted(widget, receiver, actions):
    widget._live_setup = (receiver, actions)
    for action in actions:
        name = action.func.attr
        if name in _SETTERS and not action.keywords and all(isinstance(n, ast.Constant) for n in action.args):
            getattr(widget, name)(*(n.value for n in action.args))
        elif name != "connect":
            raise ValueError(f"无法安全装配新增控件的方法 {name}")


def connect_inserted(host, widget):
    receiver, actions = widget._live_setup
    for action in actions:
        if action.func.attr != "connect":
            continue
        signal = action.func.value
        callback = _field(action.args[0], receiver) if len(action.args) == 1 and not action.keywords else None
        if (
            not isinstance(signal, ast.Attribute)
            or signal.attr not in {"clicked", "toggled", "pressed", "released"}
            or not callback
        ):
            raise ValueError("新增控件只能直接连接宿主方法")
        getattr(widget, signal.attr).connect(getattr(host, callback))


def _create(host, receiver, place, module, undo):
    layout = _layout(host, place.layout)
    parent = layout.parentWidget()
    if parent is None:
        raise ValueError("动态控件的布局失效")
    call = place.ctor
    cls = vars(module).get(call.func.id)
    if cls is None and call.func.id in _BUILTINS:
        cls = vars(QtWidgets)[call.func.id]
    if (
        not isinstance(cls, type)
        or not issubclass(cls, QWidget)
        or (cls not in (vars(QtWidgets)[k] for k in _BUILTINS) and cls.__module__ != module.__name__)
    ):
        raise ValueError(f"无法安全装配新增控件 {call.func.id}")
    if place.stretch < 0 or any(k.arg != "parent" for k in call.keywords):
        raise ValueError("新增控件使用了无法回放的布局参数")
    if place.field and (place.field in vars(host) or any(place.field in vars(c) for c in type(host).__mro__)):
        raise ValueError("新增控件会覆盖已有属性")
    args = list(call.args)
    positional = args and (isinstance(args[-1], ast.Name) and args[-1].id == receiver or _field(args[-1], receiver))
    if positional:
        args.pop()
    if any(not isinstance(n, ast.Constant) for n in args):
        raise ValueError("新增控件需使用直接的字面量构造参数")
    values = [n.value for n in args]
    if positional:
        values.append(parent)
    children = set(parent.children())
    try:
        widget = cls(*values, **({"parent": parent} if call.keywords else {}))
    except BaseException:
        for child in parent.children():
            if child not in children and isinstance(child, cls):
                _discard(child)
        raise
    undo.callback(_discard, widget)
    widget.setParent(parent)
    widget.hide()
    setup_inserted(widget, receiver, place.setup)
    validate_widget(widget)
    connect_inserted(host, widget)
    if place.field:
        vars(host)[place.field] = widget
        undo.callback(vars(host).pop, place.field, None)
    _insert(host, place, layout, widget, undo)
    undo.after_commit(widget.show)
    return widget


def _insert(host, place, layout, widget, undo):
    if place.stretch < 0:
        raise ValueError("新增控件使用了无法回放的布局参数")
    position = place.index
    if position is None:
        following = vars(host).get(place.next_field)
        position = layout.indexOf(following) if isinstance(following, QWidget) else -1
    layout.insertWidget(position, widget, place.stretch)
    undo.callback(layout.removeWidget, widget)


def _caption_changes(before, after):
    """无实例字段的行内标签和无 parent 构造的局部按钮，只识别同一布局中单独修改的字面文案。"""
    from ..live_ui import _LOCAL_LABELS

    if before.keys() != after.keys():
        return
    for key, old in before.items():
        new = after[key]
        if old.field or old.layout is None or old.layout != new.layout or old.index != new.index:
            continue
        kind = _LOCAL_LABELS.get(old.ctor.func.id)
        if kind is None or old.ctor.func.id != new.ctor.func.id:
            continue
        if not old.ctor.args or not new.ctor.args or (not key.startswith("inline:") and len(old.ctor.args) != 1):
            continue
        left, right = old.ctor.args[0], new.ctor.args[0]
        if not (isinstance(left, ast.Constant) and isinstance(right, ast.Constant)):
            continue
        if isinstance(left.value, str) and left.value and isinstance(right.value, str) and left.value != right.value:
            yield old.layout, kind, left.value, right.value


def _update_captions(host, captions, undo):
    from ..live_ui import _apply, _text_label

    # 同一轮可能交换两个标题。先按旧版确定所有目标，重复、已删除或被业务改写的文案跳过。
    targets = {}
    for path, kind, previous, text in captions:
        try:
            layout = _layout(host, path)
        except ValueError:
            continue
        matches = [
            child
            for index in range(layout.count())
            if type(child := layout.itemAt(index).widget()) is kind and _text_label(child) and child.text() == previous
        ]
        if len(matches) == 1:
            child = matches[0]
            targets[child] = (previous, text) if child not in targets else None
    for child, values in targets.items():
        if values:
            previous, text = values
            _apply(child, (), "setText", (previous,), (text,), None, undo)


def sync_layout(host, change, receiver, undo, plans=None):
    """只接管本轮新增或之前已由本协议创建的控件。旧对象的销毁延迟到整组提交。"""
    if plans is None:
        plans = {}
    key = (change.before, change.after, receiver)
    if key not in plans:
        before, after = _placements(change.before, receiver), _placements(change.after, receiver)
        plans[key] = before, after, tuple(_caption_changes(before, after))
    before, after, captions = plans[key]
    if captions:
        _update_captions(host, captions, undo)
    if not before and not after:
        return
    owned = vars(host).get("_live_insertions", {})
    updated = owned.copy()
    for key in dict.fromkeys((*after, *before)):
        token = (change.owner, change.name, key)
        old, new = before.get(key), after.get(key)
        if old is not None and (token not in owned or (new and old.signature() == new.signature())):
            continue
        if token in owned:
            if old is None:
                raise ValueError("动态控件的源码基线已改变")
            widget = owned[token]
            layout = _layout(host, old.layout)
            idx = layout.indexOf(widget)
            if idx < 0 or old.field and vars(host).get(old.field) is not widget:
                raise ValueError("动态控件已由其他布局或宿主接管")
            if new and old.layout == new.layout and old.signature()[1:3] == new.signature()[1:3]:
                undo.callback(layout.insertWidget, idx, widget, layout.stretch(idx))
                layout.removeWidget(widget)
                _insert(host, new, layout, widget, undo)
                continue
            if old.field:
                undo.callback(setattr, host, old.field, widget)
                del vars(host)[old.field]
            undo.callback(layout.insertWidget, idx, widget, layout.stretch(idx))
            layout.removeWidget(widget)
            # 本轮也可能撤回控件类。让后续实例迁移跳过这个待释放控件，回滚时恢复原状态。
            fields = vars(widget)
            if "_live_retired" in fields:
                undo.callback(fields.__setitem__, "_live_retired", fields["_live_retired"])
            else:
                undo.callback(fields.pop, "_live_retired", None)
            fields["_live_retired"] = True
            undo.after_commit(_discard, widget)
            updated.pop(token)
        if new:
            updated[token] = _create(host, receiver, new, change.module, undo)
    if updated != owned:
        undo.callback(setattr, host, "_live_insertions", owned)
        host._live_insertions = updated
