"""仅回放明确归属于当前控件的定时器声明；不启动计时，不执行插件表达式。"""

import ast
import inspect

from PyQt5.QtCore import QElapsedTimer, QTimer, Qt

from drifox_zero.live_instances import MigrationError, count
from .live_component import _writes


def _field(node):
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self":
        return node.attr
    return None


def _dispose(timer):
    timer.stop()
    timer.setParent(None)
    timer.deleteLater()


def _configure(widget, timer, call, change, field, undo):
    fn = call.func
    if not call.keywords and len(call.args) == 1:
        arg = call.args[0]
        if fn.attr == "connect" and isinstance(fn.value, ast.Attribute) and fn.value.attr == "timeout":
            slot = _field(arg)
            if slot and inspect.isfunction(inspect.getattr_static(type(widget), slot, None)):
                connection = timer.timeout.connect(getattr(widget, slot))
                undo.callback(timer.disconnect, connection)
                count(undo, "signals_connected")
                return
        if _field(fn.value) == field:
            if fn.attr == "setSingleShot" and isinstance(arg, ast.Constant) and type(arg.value) is bool:
                timer.setSingleShot(arg.value)
                return
            if fn.attr == "setInterval" and isinstance(arg, ast.Constant) and type(arg.value) is int and arg.value >= 0:
                timer.setInterval(arg.value)
                return
            if (fn.attr == "setTimerType" and isinstance(arg, ast.Attribute) and isinstance(arg.value, ast.Name)
                    and vars(change.module).get(arg.value.id) is Qt
                    and arg.attr in ("PreciseTimer", "CoarseTimer", "VeryCoarseTimer")):
                timer.setTimerType(getattr(Qt, arg.attr))
                return
    raise MigrationError(change, "unsupported_resource_setup", field)


def _timer_plan(before, after):
    """提取可能的资源声明与配置语句。构造器绑定和字段冲突留到每个实例上检查。"""
    old = {_field(n) for n in ast.walk(before) if isinstance(n, ast.Attribute)} if before else set()
    statements = []
    for stmt in after.body:
        if any(isinstance(n, ast.Return) for n in ast.walk(stmt)):
            break
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            field = _field(stmt.targets[0])
            call = stmt.value
            if field and field not in old and isinstance(call, ast.Call) and isinstance(call.func, ast.Name):
                statements.append((field, call))
        elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            fn = stmt.value.func
            if not isinstance(fn, ast.Attribute):
                continue
            target = fn.value.value if fn.attr == "connect" and isinstance(fn.value, ast.Attribute) else fn.value
            if field := _field(target):
                statements.append((field, stmt.value))
    return _writes(after), statements


def migrate_timers(widget, changes, undo, plans=None):
    if plans is None:
        plans = {}
    for change in changes:
        if change.name != "__init__" or not isinstance(change.after, ast.FunctionDef):
            continue
        key = (change.before, change.after)
        if key not in plans:
            plans[key] = _timer_plan(*key)
        writes, statements = plans[key]
        timers = {}
        for field, call in statements:
            if isinstance(call.func, ast.Name):
                factory = vars(change.module).get(call.func.id)
                if factory is not QElapsedTimer and factory is not QTimer:
                    continue
                if writes[field] != 1 or field in vars(widget) or any(field in vars(t) for t in type(widget).__mro__):
                    raise MigrationError(change, "resource_conflict", field)
                if factory is QElapsedTimer and not call.args and not call.keywords:
                    resource = QElapsedTimer()
                elif (factory is QTimer and not call.keywords and len(call.args) == 1
                      and isinstance(call.args[0], ast.Name) and call.args[0].id == "self"):
                    resource = timers[field] = QTimer(widget)
                    undo.callback(_dispose, resource)
                else:
                    raise MigrationError(change, "unsupported_resource_setup", field)
                vars(widget)[field] = resource
                undo.callback(vars(widget).pop, field, None)
                count(undo, "fields_migrated")
            elif field in timers:
                _configure(widget, timers[field], call, change, field, undo)
