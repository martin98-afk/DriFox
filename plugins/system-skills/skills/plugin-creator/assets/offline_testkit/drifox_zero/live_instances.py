"""存量对象的静态字段计划。实例枚举、资源构造与状态交接由所有者负责。"""

import ast
import inspect
from collections import Counter
from types import MemberDescriptorType


class MigrationError(ValueError):
    def __init__(self, change, reason, field=""):
        self.change = change
        self.reason = reason
        self.field = field
        super().__init__(f"{reason}: {change.name} {field}")


def count(undo, key, amount=1):
    # 适配器也可用普通 ExitStack 单独预览，此时没有发布回执。
    if hasattr(undo, "metrics"):
        undo.metrics[key] += amount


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
    """提取无条件且唯一的新字段。只自动补字面量；其余依赖必须由适配器满足。"""
    defaults = {}
    changed = {change.name for change in changes if change.name != "__init__"}
    constructors = [change for change in changes if change.name == "__init__"]
    # 没有构造函数改动就没有需要补齐的字段，无须遍历每个方法的整棵语法树。
    if not constructors:
        return defaults, changed, {}
    previous, writes = Counter(), Counter()
    for change in constructors:
        if isinstance(change.before, ast.FunctionDef):
            previous.update(_writes(change.before))
        if isinstance(change.after, ast.FunctionDef):
            writes.update(_writes(change.after))
    required = {}
    reads = set()
    if writes.keys() - previous.keys():
        for change in changes:
            if change.name != "__init__" and isinstance(change.after, (ast.FunctionDef, ast.AsyncFunctionDef)):
                reads.update(
                    n.attr
                    for n in ast.walk(change.after)
                    if isinstance(n, ast.Attribute)
                    and isinstance(n.ctx, ast.Load)
                    and isinstance(n.value, ast.Name)
                    and n.value.id == "self"
                )
    for change in constructors:
        if not all(isinstance(n, ast.FunctionDef) for n in (change.before, change.after)):
            changed.add("__init__")
            continue
        rest = []
        may_exit = False
        for stmt in change.after.body:
            rest.append(stmt)
            # 赋值和表达式语句不能包含 return。分支、嵌套定义等仍按原规则保守检查。
            if not may_exit and not isinstance(stmt, (ast.Assign, ast.AnnAssign, ast.Expr)):
                may_exit = any(isinstance(expr, ast.Return) for expr in ast.walk(stmt))
            if may_exit:
                continue
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                target = stmt.targets[0]
            elif isinstance(stmt, ast.AnnAssign):
                target = stmt.target
            else:
                continue
            if not (
                isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name) and target.value.id == "self"
            ):
                continue
            field = target.attr
            if previous[field] or writes[field] != 1 or field.startswith(("__", "_live_")) or stmt.value is None:
                continue
            if field in reads:
                required[field] = (change, stmt)
            if any(isinstance(expr, ast.Call) for expr in ast.walk(stmt.value)):
                continue
            try:
                ast.literal_eval(stmt.value)
            except TypeError, ValueError, SyntaxError, RecursionError:
                continue
            defaults[field] = stmt.value
            rest.pop()
        if not (
            len(rest) == len(change.before.body)
            and all(ast.compare(a, b) for a, b in zip(rest, change.before.body))
            and ast.compare(change.before.args, change.after.args)
        ):
            changed.add("__init__")
    return defaults, changed, required


def _unseed(fields, names):
    for name in reversed(names):
        fields.pop(name, None)


def seed_fields(instance, defaults, undo):
    """按实例复制，绝不覆盖已有字段或触发描述符。"""
    if not defaults:
        return
    fields = getattr(instance, "__dict__", None)
    if fields is None:
        return
    added = []
    for name, value in defaults.items():
        if name in fields or any(name in vars(cls) for cls in type(instance).__mro__):
            continue
        if not added:
            undo.callback(_unseed, fields, added)
        added.append(name)
        fields[name] = value.value if isinstance(value, ast.Constant) else ast.literal_eval(value)
    if added:
        count(undo, "fields_migrated", len(added))


def check_fields(instance, required):
    for name, (change, _) in required.items():
        try:
            field = inspect.getattr_static(instance, name)
            # 未初始化的槽位也有类级描述符。只检查内建槽位，不能执行用户属性。
            if isinstance(field, MemberDescriptorType) and field is inspect.getattr_static(type(instance), name, None):
                field.__get__(instance)
        except AttributeError:
            raise MigrationError(change, "missing_instance_field", name) from None
