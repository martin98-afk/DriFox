"""随包插件的源码更新。保留正在使用的对象和回调，禁止重新执行模块级初始化。"""

from __future__ import annotations

import ast
import inspect
import linecache
import logging
import operator
import re
import sys
import time
import types
from collections import Counter
from contextlib import ExitStack, asynccontextmanager, contextmanager
from enum import EnumType
from functools import lru_cache
from dataclasses import dataclass
from importlib.machinery import PathFinder, SourceFileLoader
from importlib.util import cache_from_source, decode_source, resolve_name, spec_from_file_location
from pathlib import Path
from threading import Lock, RLock
from weakref import ReferenceType, WeakKeyDictionary, ref

from drifox_zero.distribution import bundled, root, trusted_path
from drifox_zero.loaders._source_file import read_source as _read_source
from drifox_zero.loaders._source_snapshot import Snapshot, SnapshotStore, matches_source, pack_source, unpack_source

logger = logging.getLogger(__name__)
_lock = RLock()
_sources: dict[Path, Snapshot] = {}
_epoch = object()


class _Pending(set[Path]):
    """按路径查询待重试状态，同时保留每个失败事务的边界。只整批替换，不原地修改。"""

    def __init__(self, groups):
        self.batches = tuple(frozenset(group) for group in groups)
        super().__init__(path for group in self.batches for path in group)


_retry: dict[Path, _Pending] = {}
_functions = (ast.FunctionDef, ast.AsyncFunctionDef)
# 记录在线新增的绑定。启动时已有的私有声明另行检查源码引用和运行时归属。
_introduced = WeakKeyDictionary()
_receipts: dict[str, dict] = {}
# 视图和入口提交会调用插件。同一线程持有 RLock 时也不能再次提交同一插件。
_refreshing: set[str] = set()


def reload_status(name: str) -> dict:
    """每个随包插件只保留最后一次事务，不暴露路径、代码或异常正文。"""
    return {key: value.copy() if isinstance(value, list) else value for key, value in _receipts.get(name, {}).items()}


def source_revision(name: str, relative: str) -> dict:
    """对照已发布的源码基线与磁盘文件。只接受已跟踪的随包模块，不返回代码。"""
    from hashlib import sha256

    directory = root() / "plugins" / name
    if not trusted_path(directory) or directory.name != name:
        raise PermissionError("插件目录无效")
    directory = directory.resolve()
    path = directory / relative
    if not path.is_relative_to(directory) or ".." in path.parts or path.relative_to(directory).as_posix() != relative:
        raise ValueError("源码路径无效")
    with _lock:
        snapshot = _sources.get(path)
        pending = path in _retry.get(directory, ())
        generation = _receipts.get(name, {}).get("generation", 0)
    if snapshot is None:
        return {"file": relative, "state": "untracked", "generation": generation}
    source = unpack_source(snapshot)
    published = sha256(source).hexdigest()
    disk = None
    try:
        current = _read_source(path, max(_BATCH_BYTES, len(source)) + 1, confined=True)
        if len(current) <= max(_BATCH_BYTES, len(source)):
            disk = sha256(current).hexdigest()
    except OSError:
        pass
    return {
        "file": relative, "generation": generation, "published_sha256": published, "disk_sha256": disk,
        "state": "pending" if pending else "current" if disk == published else "changed" if disk else "unavailable",
    }


class _CallbackSignatureChanged(ValueError):
    """原调用方仍持有回调，无法在运行中改变其调用约定。"""


class _DataclassFieldChanged(ValueError):
    """替换类属性无法同步 dataclass 已生成的构造函数和字段元数据。"""


class _ClosureChanged(ValueError):
    """回调捕获的局部变量已经改变。"""


class _StructureRejected(ValueError):
    """模块结构与运行中版本不兼容，携带机读原因和行号，不暴露源码正文。"""

    def __init__(self, message, detail="", line=None):
        super().__init__(message)
        self.detail = detail
        self.line = line


class ReloadTransaction(ExitStack):
    """默认逆序回滚。整批通过后才允许释放上一版资源。"""

    def __init__(self):
        super().__init__()
        self._retire = ExitStack()
        self.metrics = Counter()

    def after_commit(self, callback, /, *args, **kwargs):
        self._retire.callback(callback, *args, **kwargs)

    def commit(self):
        self.pop_all()
        # 已切换到新版本。某项清理失败不应让其它旧资源泄漏或触发错误的重试。
        try:
            self._retire.close()
        except Exception:
            logger.exception("清理上一版插件资源失败")


@dataclass(frozen=True)
class Change:
    """一次安全替换的源码位置。由插件自己决定如何同步现有对象的状态。"""

    module: types.ModuleType
    owner: type | types.ModuleType
    name: str
    before: ast.stmt | None
    after: ast.stmt | None
    previous_type: type | None = None


@dataclass(frozen=True, slots=True)
class _Edit:
    """预处理只保留定义路径和有差异的语法节点，不接触运行中的类和实例。"""

    parents: tuple[str, ...]
    name: str
    before: ast.stmt | None
    after: ast.stmt | None

    def bind(self, module):
        owner = module
        for depth, part in enumerate(self.parents, 1):
            owner = vars(owner).get(part)
            if (
                not isinstance(owner, type)
                or owner.__module__ != module.__name__
                or owner.__qualname__ != ".".join(self.parents[:depth])
            ):
                raise ValueError(f"运行时类已改变 {part}")
        if self.after is None and not isinstance(self.before, (ast.Expr, ast.Import, ast.ImportFrom)):
            if self.name not in _introduced.get(owner, {}) and not _private_declaration(
                self.name, self.before, member=bool(self.parents)
            ):
                raise _StructureRejected(f"删除原始定义需要重新加载插件 {self.name}", "definition_removed")
        previous = vars(owner).get(self.name) if isinstance(self.before, ast.ClassDef) else None
        return Change(module, owner, self.name, self.before, self.after, previous)


@dataclass(frozen=True, slots=True)
class _Prepared:
    previous: Snapshot
    source: bytes
    snapshot: bytes
    edits: tuple[_Edit, ...]
    codes: dict
    expires: float
    # 只保留编译诊断，不缓存 traceback 和工作线程的局部对象。
    syntax: tuple | None = None
    # 代码可编译，但与运行中的模块结构不兼容。尚未导入的模块仍可正常惰性加载。
    rejection: str = ""
    rejection_detail: str = ""
    rejection_line: int | None = None
    entry_code: types.CodeType | None = None
    extension: bool = False


_prepared: dict[Path, _Prepared] = {}
_prepare_lock = Lock()
_MAX_FILES = 8
_MAX_EVENTS = 128
_MAX_BYTES = 2 * 1024 * 1024
_BATCH_BYTES = 4 * 1024 * 1024


def expire_prepared():
    with _prepare_lock:
        if _prepared:
            now = time.monotonic()
            for path, plan in tuple(_prepared.items()):
                if plan.expires <= now:
                    del _prepared[path]


def track(name: str, directory: Path, *, epoch=None) -> None:
    """在文件监听开始前留存源码。没有源码的冻结分发包只支持替换服务入口。"""
    if name not in bundled() or not trusted_path(directory):
        return
    epoch = _epoch if epoch is None else epoch
    directory = directory.resolve()
    store = SnapshotStore()
    paths = (*bundled()[name].get("reload_paths", {}), "services")
    for item in paths:
        base = directory / item
        files = base.rglob("*.py") if base.is_dir() else (base,)
        for path in files:
            try:
                if path.suffix != ".py" or not path.is_file() or path.is_symlink():
                    continue
                path = path.resolve()
                if not path.is_relative_to(directory) or path in _sources:
                    continue
                data = store.store(pack_source(_read_source(path)))
                with _lock:
                    if epoch is not _epoch:
                        return
                    _sources.setdefault(path, data)
            except OSError:
                logger.debug("无法留存插件源码 %s", path, exc_info=True)


class _TurnSource(SourceFileLoader):
    def __init__(self, name, filename, snapshot):
        super().__init__(name, filename)
        self.snapshot = snapshot

    def get_code(self, fullname):
        return self.source_to_code(unpack_source(self.snapshot), self.path)


class _TurnFinder:
    """回合中首次导入也只能看见已发布的 Python 源码。仅匹配受管目录的确切包名。"""

    @staticmethod
    def find_spec(fullname, path=None, target=None):
        if not path or not fullname.startswith("plugins."):
            return None
        from drifox_zero import turns

        if not turns.active():
            return None
        parts = fullname.split(".")
        if len(parts) < 3 or not bundled().get(parts[1], {}).get("system_services", {}).get("turn_bound"):
            return None
        base = root().joinpath(*parts)
        if str(base.parent) not in path:
            return None
        for filename in (base / "__init__.py", base.with_suffix(".py")):
            snapshot = _sources.get(filename)
            if snapshot is not None:
                loader = _TurnSource(fullname, str(filename), snapshot)
                return spec_from_file_location(fullname, filename, loader=loader)
        return None


def track_sources(*, refresh_only: bool = False) -> None:
    epoch = _epoch
    with _lock:
        if not getattr(sys, "frozen", False) and _TurnFinder not in sys.meta_path and PathFinder in sys.meta_path:
            sys.meta_path.insert(sys.meta_path.index(PathFinder), _TurnFinder)
    for name, manifest in bundled().items():
        if epoch is not _epoch:
            return
        if not refresh_only or manifest["system_services"].get("refresh"):
            track(name, root() / "plugins" / name, epoch=epoch)


def _source_changed(path: Path, previous: Snapshot) -> bool:
    # read_source 已核验普通文件、链接和读取前后身份。仅异常时再区分删除与临时不可读。
    try:
        current = _read_source(path)
    except OSError:
        if not path.is_file() or path.is_symlink():
            return True
        raise
    return not matches_source(previous, current)


def missed_changes() -> set[Path]:
    """文件监听器接管后补齐之前保存的源码。按内容比较，兼容同秒等长保存。"""
    with _lock:
        initial = tuple(_sources.items())
    changed = set()
    for path, previous in initial:
        try:
            if _source_changed(path, previous):
                changed.add(path)
        except FileNotFoundError:
            changed.add(path)
        except OSError:
            logger.debug("无法核对插件源码 %s", path, exc_info=True)
    return changed


def clear() -> None:
    global _epoch
    with _lock:
        _epoch = object()
        if _TurnFinder in sys.meta_path:
            sys.meta_path.remove(_TurnFinder)
        _sources.clear()
        _retry.clear()
        _introduced.clear()
        _receipts.clear()
        with _prepare_lock:
            _prepared.clear()


def _key(node):
    if isinstance(node, _functions):
        return node.name, next(
            (d.attr for d in node.decorator_list if isinstance(d, ast.Attribute) and d.attr in ("setter", "deleter")),
            "",
        )
    if isinstance(node, ast.ClassDef):
        return node.name, "class"
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if len(targets) == 1 and isinstance(targets[0], ast.Name):
            return targets[0].id, "value"
    return None


def _shadowed_method(nodes, start, end):
    """后一个同名方法覆盖前一个时，只有确认类体未使用前者才能略过它。"""
    first = nodes[start]
    if not isinstance(first, _functions) or first.decorator_list or first.type_params:
        return False
    if first.args.defaults or any(value is not None for value in first.args.kw_defaults):
        return False
    # 不穿过赋值、调用等类体语句。方法体不会在建类时执行，但装饰器和默认值会。
    for stmt in nodes[start + 1 : end + 1]:
        if not isinstance(stmt, _functions):
            return False
        for decorator in stmt.decorator_list:
            if not isinstance(decorator, ast.Name) or decorator.id not in {"staticmethod", "classmethod", "property"}:
                return False
        for value in (*stmt.args.defaults, *stmt.args.kw_defaults):
            if value is not None and not isinstance(value, ast.Constant):
                return False
    return True


def _index(nodes, *, in_class=False):
    result, other, positions = {}, [], {}
    for index, stmt in enumerate(nodes):
        key = _key(stmt)
        if key is not None:
            if key in result and not (in_class and _shadowed_method(nodes, positions[key], index)):
                other.append(result[key])
            result[key] = stmt
            positions[key] = index
        else:
            other.append(stmt)
    return result, other


def _codes(code):
    for sub in code.co_consts:
        if isinstance(sub, types.CodeType):
            yield (sub.co_qualname, sub.co_firstlineno), sub
            yield from _codes(sub)


def _same(before, after):
    return len(before) == len(after) and all(ast.compare(left, right) for left, right in zip(before, after))


def _import_map(nodes):
    # 普通 import 与 from 导入按绑定名比较，允许格式化工具合并或拆行。
    # 星号导入、future 语句及所有初始化逻辑仍逐条保留在 other 中。
    bindings, other, lines = {}, [], {}
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                # import a.b 绑定顶层包 a；带 as 时绑定完整模块路径。
                target = alias.name if alias.asname else alias.name.split(".", 1)[0]
                name = alias.asname or target
                bindings.setdefault(name, []).append((-1, target, ""))
                lines.setdefault(name, getattr(node, "lineno", None))
            continue
        if (
            not isinstance(node, ast.ImportFrom)
            or node.module == "__future__"
            or any(a.name == "*" for a in node.names)
        ):
            other.append(node)
            continue
        for alias in node.names:
            name = alias.asname or alias.name
            bindings.setdefault(name, []).append((node.level, node.module or "", alias.name))
            lines.setdefault(name, getattr(node, "lineno", None))
    return bindings, other, lines


def _other_change(before, after):
    """定位第一条变化的顶层初始化语句，区分导入与普通初始化。"""
    for index in range(max(len(before), len(after))):
        old = before[index] if index < len(before) else None
        new = after[index] if index < len(after) else None
        if old is not None and new is not None and ast.compare(old, new):
            continue
        node = new if new is not None else old
        detail = "import_changed" if isinstance(node, (ast.Import, ast.ImportFrom)) else "initialization_changed"
        return detail, getattr(node, "lineno", None)
    return "initialization_changed", None


def _argument_names(args):
    names = {arg.arg for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    if args.vararg is not None:
        names.add(args.vararg.arg)
    if args.kwarg is not None:
        names.add(args.kwarg.arg)
    return names


def _scope_bindings(body, names=()):
    """收集当前作用域绑定的名字，不进入嵌套函数 / 类 / 推导式作用域。"""
    bound = set(names)
    declared_global = set()
    stack = list(body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Global):
            declared_global.update(node.names)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(node.name)
        elif isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            continue
        elif isinstance(node, ast.Import):
            for alias in node.names:
                bound.add(alias.asname or alias.name.split(".", 1)[0])
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name != "*":
                    bound.add(alias.asname or alias.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            bound.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        stack.extend(ast.iter_child_nodes(node))
    return bound - declared_global


class _ModuleNameUse(ast.NodeVisitor):
    """移除模块级导入时，检查剩余代码是否仍从模块作用域读取该名字。"""

    def __init__(self, name):
        self.name = name
        self.found = False
        self.scopes = []

    def _shadowed(self):
        return any(self.name in names for _, names in self.scopes)

    def visit_Name(self, node):
        if (
            not self.found
            and isinstance(node.ctx, ast.Load)
            and node.id == self.name
            and not self._shadowed()
        ):
            self.found = True

    def _visit_outer_parts(self, parts):
        for part in parts:
            if part is not None:
                self.visit(part)

    def _visit_function(self, node):
        defaults = (*node.args.defaults, *(d for d in node.args.kw_defaults if d is not None))
        annotations = [arg.annotation for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)]
        if node.args.vararg is not None:
            annotations.append(node.args.vararg.annotation)
        if node.args.kwarg is not None:
            annotations.append(node.args.kwarg.annotation)
        annotations.append(node.returns)
        self._visit_outer_parts((*node.decorator_list, *defaults, *annotations))
        outer = self.scopes
        # 类作用域不会成为方法的闭包；方法体内的名字只向上找函数作用域或模块。
        self.scopes = [entry for entry in outer if entry[0] == "function"]
        self.scopes.append(("function", _scope_bindings(node.body, _argument_names(node.args))))
        for stmt in node.body:
            self.visit(stmt)
        self.scopes = outer

    def visit_FunctionDef(self, node):
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node):
        self._visit_function(node)

    def visit_ClassDef(self, node):
        self._visit_outer_parts((*node.decorator_list, *node.bases, *(kw.value for kw in node.keywords)))
        self.scopes.append(("class", _scope_bindings(node.body)))
        for stmt in node.body:
            self.visit(stmt)
        self.scopes.pop()

    def visit_Lambda(self, node):
        outer = self.scopes
        self.scopes = [entry for entry in outer if entry[0] == "function"]
        self.scopes.append(("function", _argument_names(node.args)))
        self.visit(node.body)
        self.scopes = outer


def _references_module_name(name, statements):
    finder = _ModuleNameUse(name)
    for stmt in statements:
        finder.visit(stmt)
        if finder.found:
            return True
    return False


def _import_changes(module_name, package, old_other, new_other, definitions):
    old, before, old_lines = _import_map(old_other)
    new, after, new_lines = _import_map(new_other)
    if not _same(before, after):
        detail, line = _other_change(before, after)
        raise _StructureRejected(f"{module_name} 的导入或初始化语句改变，需要重新加载插件", detail, line)
    for name in sorted(old.keys() | new.keys()):
        if old.get(name) == new.get(name):
            continue
        candidates = old.get(name) or new[name]
        if name in definitions or name in old and name in new or len(candidates) != 1 or name.startswith("__"):
            raise _StructureRejected(f"不能在线覆盖已有的名称 {name}", "name_conflict")
        level, source, member = candidates[0]
        if level > 0:
            source = resolve_name("." * level + source, package)
        owner = ".".join(module_name.split(".")[:2])
        if (source == "plugins" or source.startswith("plugins.")) and not (
            source == owner or source.startswith(owner + ".")
        ):
            raise _StructureRejected("插件间必须通过已声明的服务协作", "cross_plugin_import")
        if level < 0:
            # 普通 import 只接受已加载模块的引用，不在此执行新的导入。
            node = ast.Import(names=[ast.alias(name=source, asname=None if name == source else name)])
        else:
            node = ast.ImportFrom(module=source, names=[ast.alias(name=member, asname=name)], level=0)
        line = new_lines.get(name) if name in new else old_lines.get(name)
        if line is not None:
            node.lineno = line
        yield _Edit((), name, node if name in old else None, node if name in new else None)


def _install(item, value, undo):
    owner, name = item.owner, item.name
    added = _introduced.setdefault(owner, {})
    if item.before is None:
        if name.startswith("__") or name in vars(owner):
            raise ValueError(f"不能在线覆盖已有名称 {name}")
        undo.callback(added.pop, name, None)
    elif name in added:
        undo.callback(added.__setitem__, name, added[name])
    else:
        _set(undo, owner, name, value)
        return
    _set(undo, owner, name, value)
    # 函数的 globals 可能经模块字典持有类本身，不能因此阻止插件旧代回收。
    if type(value) in (classmethod, staticmethod) and isinstance(item.after, _functions):
        added[name] = (type(value), ref(value.__func__))
    else:
        added[name] = ref(value) if isinstance(value, (types.FunctionType, type, _LRU_TYPE)) else value


def _private_declaration(name, node, *, member):
    if not name.startswith("_") or name.startswith("__"):
        return False
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
        return name.isupper() and node.value is not None
    return not member and isinstance(node, _functions) and not node.decorator_list and not node.type_params


def _original_binding(item):
    """仅撤销仍与旧声明一致的私有值或同模块普通函数，不触发用户相等性判断。"""
    owner, name = item.owner, item.name
    if name not in vars(owner):
        return False
    current = vars(owner)[name]
    if isinstance(item.before, _functions):
        if type(current) is not types.FunctionType or current.__globals__ is not vars(owner):
            return False
        code = getattr(current, "__drifox_dispatch__", current).__code__
        return code.co_qualname == name and Path(code.co_filename) == Path(item.module.__file__)
    node = item.before.value
    if isinstance(node, ast.Dict) and name.endswith(("_CACHE", "_MEMO")):
        if type(current) is not dict or not all(
            type(k) is str and type(v) in (str, int, bool, type(None)) for k, v in current.items()
        ):
            return False
        return current == ast.literal_eval(node)
    if type(current) not in (int, float, str, bool, bytes, complex, type(None), re.Pattern):
        return False
    expected = _declaration(item.module, node, name)
    return type(expected) is type(current) and current == expected


def _withdraw(item, undo):
    owner, name = item.owner, item.name
    added = _introduced.get(owner, {})
    if isinstance(item.before, (ast.ImportFrom, ast.Import)) and name not in added:
        # 原始导入引用不拥有源对象。只有它仍精确指向已加载模块的原属性时才能撤销。
        expected = _import_value(item.before)
        if name not in vars(owner) or vars(owner)[name] is not expected:
            raise ValueError(f"不能在线删除已重绑定的导入 {name}")
        undo.callback(setattr, owner, name, expected)
        delattr(owner, name)
        return
    if name not in added and _private_declaration(name, item.before, member=owner is not item.module):
        if not _original_binding(item):
            raise ValueError(f"不能在线删除已改变的私有声明 {name}")
        undo.callback(setattr, owner, name, vars(owner)[name])
        delattr(owner, name)
        return
    expected = added.get(name)
    if isinstance(item.before, _functions) and isinstance(expected, tuple):
        descriptor, fn = expected
        current = vars(owner).get(name)
        if type(current) is not descriptor or current.__func__ is not fn():
            raise ValueError(f"不能在线删除已重绑定的方法 {name}")
        expected = current
    if isinstance(expected, ReferenceType):
        expected = expected()
    if name not in added or name not in vars(owner) or vars(owner)[name] is not expected:
        raise ValueError(f"不能在线删除原始定义或已重绑定的名称 {name}")
    undo.callback(added.__setitem__, name, added.pop(name))
    undo.callback(setattr, owner, name, expected)
    delattr(owner, name)


def _import_value(node):
    # 不执行任何导入、模块级 __getattr__ 或延迟初始化代码。
    if isinstance(node, ast.Import):
        target = node.names[0].name
        source = sys.modules.get(target)
        if type(source) is not types.ModuleType:
            raise ValueError(f"{target} 未就绪")
        return source
    source = sys.modules.get(node.module)
    member = node.names[0].name
    if type(source) is not types.ModuleType or member not in vars(source):
        raise ValueError(f"{node.module}.{member} 未就绪")
    return vars(source)[member]


def _ensure_local_import(node, directory, snapshots, undo, visiting):
    """只从受管快照构造首次引用的同插件模块，不运行模块代码或导入钩子。"""
    prefix = f"plugins.{directory.name}."
    if isinstance(node, ast.Import):
        target = node.names[0].name
    else:
        target = node.module
        parent = sys.modules.get(target)
        if type(parent) is types.ModuleType and "__path__" in vars(parent):
            member = node.names[0].name
            if member in vars(parent):
                return
            target += "." + member  # from . import helper
    if not target.startswith(prefix) or target in sys.modules:
        return
    parts = target.removeprefix(prefix).split(".")
    if not all(p.isidentifier() and not p.startswith("__") for p in parts):
        raise ValueError("无效的插件模块名")
    path = directory.joinpath(*parts).with_suffix(".py")
    snapshot = snapshots.get(path) or _sources.get(path)
    if snapshot is None or path.is_symlink() or path.resolve() != path:
        raise ValueError(f"{target} 没有受管源码快照")
    allowed = (*bundled()[directory.name].get("reload_paths", {}), "services")
    if not any(path.is_relative_to(directory / base) for base in allowed):
        raise ValueError(f"{target} 不在受管范围内")
    package, _, short = target.rpartition(".")
    parent = sys.modules.get(package)
    if (type(parent) is not types.ModuleType or short in vars(parent)
            or str(path.parent) not in vars(parent).get("__path__", ())):
        raise ValueError(f"{package} 未就绪或模块名称已占用")
    if target in visiting or len(visiting) >= 32:
        raise ValueError("辅助模块存在循环或依赖过深")
    # 复用已有的静态差分、跨插件检查及函数/常量构造。绝不 exec 模块体。
    source = unpack_source(snapshot)
    tree = ast.parse(source, str(path))
    for stmt in tree.body:
        if isinstance(stmt, ast.ImportFrom) and stmt.module == "__future__":
            if any(a.name != "annotations" for a in stmt.names):
                raise ValueError("不支持该编译指令")
    baseline = b"from __future__ import annotations\n" if any(
        isinstance(n, ast.ImportFrom) and n.module == "__future__" for n in tree.body
    ) else b""
    plan = _analyze(path, target, None, source, baseline)
    if plan.rejection:
        raise ValueError(plan.rejection)
    module = types.ModuleType(target)
    module.__file__ = str(path)
    module.__package__ = package
    module.__spec__ = spec_from_file_location(target, path)
    module.__loader__ = module.__spec__.loader
    for edit in plan.edits:
        stmt = edit.after
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            _ensure_local_import(stmt, directory, snapshots, undo, visiting | {target})
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
            if isinstance(stmt.value, ast.Call):
                raise ValueError("辅助模块不允许初始化调用")
        elif not isinstance(stmt, _functions) and edit.name != "__doc__":
            raise ValueError("辅助模块只接受声明")
        _replace(edit.bind(module), plan.codes, undo)
    if target in sys.modules or short in vars(parent):
        raise ValueError("辅助模块已被并发加载")
    sys.modules[target] = module
    undo.callback(sys.modules.pop, target, None)
    _set(undo, parent, short, module)
    undo.metrics["modules_loaded"] += 1


def _doc(nodes):
    # 只有第一条字符串语句是文档。其它表达式仍按初始化代码检查。
    if nodes and isinstance(nodes[0], ast.Expr):
        value = nodes[0].value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return nodes[0], nodes[1:]
    return None, nodes


def _same_definition(prev, node, lines):
    # 两版均已完整解析。比较整个函数所在的物理行，避免对每个未修改的方法递归比较所有表达式。
    # 装饰器可能从上一行开始，仍逐项核对。编码和换行已按 Python 源文件规则解码。
    if lines and isinstance(node, _functions) and type(prev) is type(node):
        before, after = lines
        if (
            prev.col_offset == node.col_offset
            and prev.end_col_offset == node.end_col_offset
            and before[prev.lineno - 1 : prev.end_lineno] == after[node.lineno - 1 : node.end_lineno]
            and _same(prev.decorator_list, node.decorator_list)
        ):
            return True
    return ast.compare(prev, node)


def _schema(node):
    if isinstance(node, ast.ClassDef):
        for member in node.body:
            if not isinstance(member, (ast.Assign, ast.AnnAssign)):
                continue
            if _key(member) == ("LIVE_SCHEMA", "value") and isinstance(member.value, ast.Constant):
                if type(member.value.value) is int:
                    return member.value.value
    return None


def _diff(module_name, package, before, after, parents=(), *, lines=None):
    previous_doc, before = _doc(before)
    next_doc, after = _doc(after)
    if sys.flags.optimize < 2 and (
        (previous_doc is None) != (next_doc is None)
        or previous_doc and next_doc and previous_doc.value.value != next_doc.value.value
    ):
        yield _Edit(parents, "__doc__", previous_doc, next_doc)
    old, old_other = _index(before, in_class=bool(parents))
    new, new_other = _index(after, in_class=bool(parents))
    if not _same(old_other, new_other):
        if parents:
            detail, line = _other_change(old_other, new_other)
            raise _StructureRejected(f"{parents[-1]} 的初始化语句改变，需要重新加载插件", detail, line)
        definitions = {key[0] for key in old.keys() | new.keys()}
        for change in _import_changes(module_name, package, old_other, new_other, definitions):
            if change.after is None and _references_module_name(change.name, after):
                raise _StructureRejected(
                    f"移除的导入仍在使用 {change.name}", "import_in_use", getattr(change.before, "lineno", None)
                )
            yield change
    for key in old:
        if key in new:
            continue
        name, kind = key
        if (kind == "class" and parents) or any(k[0] == name for k in new):
            node = old[key]
            raise _StructureRejected(
                f"删除或更换原始定义需要重新加载插件 {name}", "definition_changed", getattr(node, "lineno", None)
            )
        yield _Edit(parents, name, old[key], None)
    for key, node in new.items():
        name, kind = key
        prev = old.get(key)
        # 类的头部和成员已分别比较，不能再对整个类递归比较一次。
        if kind != "class" and prev is not None and _same_definition(prev, node, lines):
            continue
        if kind == "class":
            if prev is None and not parents:
                yield _Edit((), name, None, node)
                continue
            if not parents and (current := _schema(prev)) is not None and _schema(node) not in (None, current):
                yield _Edit((), name, prev, node)
                continue
            if (
                not isinstance(prev, ast.ClassDef)
                or not _same(prev.bases, node.bases)
                or not _same(prev.decorator_list, node.decorator_list)
                or not _same(prev.keywords, node.keywords)
                or not _same(prev.type_params, node.type_params)
            ):
                raise _StructureRejected(
                    f"类的定义或继承关系变化，需重新创建 {name}", "definition_changed", node.lineno
                )
            yield from _diff(module_name, package, prev.body, node.body, (*parents, name), lines=lines)
        else:
            yield _Edit(parents, name, prev, node)


def _set(undo: ExitStack, owner, name, value):
    if name in vars(owner) or isinstance(owner, types.FunctionType):
        undo.callback(setattr, owner, name, getattr(owner, name))
    else:
        undo.callback(delattr, owner, name)
    setattr(owner, name, value)


_ARITHMETIC = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
}


def _literal(value):
    """允许声明值更新，禁止把可变的运行时缓存重置成初始状态。"""
    if isinstance(value, ast.BinOp) and (operation := _ARITHMETIC.get(type(value.op))):
        # 只接受有界的内置数值，不能借重载运算符调用插件代码或构造大字符串。
        if isinstance(value.right, ast.Constant) and type(value.right.value) is complex:
            return ast.literal_eval(value)
        left, right = _literal(value.left), _literal(value.right)
        if all(type(v) is float or type(v) is int and v.bit_length() <= 256 for v in (left, right)):
            try:
                result = operation(left, right)
            except ArithmeticError as exc:
                raise ValueError("无效的数值常量") from exc
            if type(result) is float or result.bit_length() <= 256:
                return result
        raise ValueError("不支持该常量运算")
    result = ast.literal_eval(value)
    if not isinstance(result, (str, bytes, int, float, complex, bool, tuple, type(None))):
        raise ValueError("有状态对象的初始化不能在线重复执行")
    hash(result)
    return result


def _signature(code, *, extra_keywords=0, extra_args=0):
    # 已连接的槽和已保存的回调仍按旧的调用约定使用参数。
    flags = (
        inspect.CO_VARARGS
        | inspect.CO_VARKEYWORDS
        | inspect.CO_GENERATOR
        | inspect.CO_COROUTINE
        | inspect.CO_ASYNC_GENERATOR
    )
    return (
        code.co_argcount - extra_args,
        code.co_posonlyargcount,
        code.co_kwonlyargcount - extra_keywords,
        code.co_flags & flags,
        code.co_varnames[code.co_posonlyargcount : code.co_argcount + code.co_kwonlyargcount - extra_keywords - extra_args],
    )


def _default(module, node):
    """默认参数可以引用本模块已经导入的枚举，不能访问任意属性或创建可变对象。"""
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        enum = vars(module).get(node.value.id)
        if type(enum) is EnumType and node.attr in vars(enum)["_member_map_"]:
            return vars(enum)["_member_map_"][node.attr]
        raise ValueError("未确认枚举成员")
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute) and isinstance(node.value.value, ast.Name):
        # 部分原生枚举把值存放在外层类型的字典里。仅查清单登记的类型，不执行 getattr。
        options = bundled()[module.__name__.split(".")[1]]["system_services"]
        owner = vars(module).get(node.value.value.id)
        if _registered(owner, options.get("live_enum_owners", ())) and not node.attr.startswith("_"):
            members = type.__getattribute__(owner, "__dict__")
            kind = members.get(node.value.attr)
            if isinstance(kind, type) and node.attr in members and type(members[node.attr]) is kind:
                return members[node.attr]
        raise ValueError("未确认嵌套枚举成员")
    return _literal(node)


def _constant(module, node):
    if isinstance(node, ast.Dict) and node.keys:
        # 不接纳空缓存、解包、列表、集合或运行期工厂。
        if None in node.keys:
            raise ValueError("常量表不支持解包")
        return {_literal(k): _constant(module, v) for k, v in zip(node.keys, node.values)}
    if isinstance(node, ast.Tuple):
        return tuple(_constant(module, value) for value in node.elts)
    return _default(module, node)


def _declaration(module, node, name=""):
    """只构造已知声明值，不执行模块提供的工厂或任意 AST。"""
    if name.isupper() and isinstance(node, (ast.Dict, ast.Attribute, ast.Tuple)):
        return _constant(module, node)
    if not isinstance(node, ast.Call):
        return _literal(node)
    target = node.func
    if not node.keywords and isinstance(target, ast.Name) and target.id == "frozenset":
        if vars(module).get(target.id, frozenset) is frozenset:
            if not node.args:
                return frozenset()
            if len(node.args) == 1 and isinstance(node.args[0], (ast.Set, ast.Tuple, ast.List)):
                return frozenset(_default(module, v) for v in node.args[0].elts)
    if (
        isinstance(target, ast.Attribute) and target.attr == "compile" and isinstance(target.value, ast.Name)
        and vars(module).get(target.value.id) is re and not node.keywords and len(node.args) in (1, 2)
    ):
        pattern = _literal(node.args[0])
        flags = 0
        if len(node.args) == 2:
            flag = node.args[1]
            if not (
                isinstance(flag, ast.Attribute) and isinstance(flag.value, ast.Name)
                and flag.value.id == target.value.id and flag.attr in {"DOTALL", "IGNORECASE", "MULTILINE", "ASCII", "VERBOSE"}
            ):
                raise ValueError("不支持的正则选项")
            flags = re.RegexFlag[flag.attr]
        if isinstance(pattern, (str, bytes)):
            return re.compile(pattern, flags)
    raise ValueError("不支持在线执行该初始化表达式")


def _service_descriptor(item, call):
    from drifox_zero.application import _Link

    target = call.func
    if not (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)) or target.attr.startswith('_'):
        return None
    provider = vars(item.module).get(target.value.id)
    if type(provider) is not _Link or call.args or call.keywords:
        return None
    owner, _, service = provider._cid.removeprefix('service.').partition(':')
    options = bundled().get(owner, {}).get('system_services', {})
    if f'{service}.{target.attr}' not in options.get('live_service_descriptors', ()):
        return None
    # 仍走消费者现有的授权链，且要求相同描述符类型已用在当前类上。
    factory = getattr(provider, target.attr)
    if not isinstance(factory, type) or not any(type(v) is factory for v in vars(item.owner).values()):
        raise ValueError("未确认事件描述符类型")
    event = factory()
    event.__set_name__(item.owner, item.name)
    return event


def _doc_value(node: ast.stmt | None) -> str | None:
    if node is None:
        return None
    if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
        return node.value.value
    raise ValueError("文档字符串节点已改变")


def _registered(value, specs):
    if not isinstance(value, type):
        return False
    for spec in specs:
        path, _, member = spec.partition(":")
        module = sys.modules.get(path)
        if type(module) is types.ModuleType and vars(module).get(member) is value:
            return True
    return False


def _descriptor(call, namespace, specs):
    return (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
            and _registered(namespace.get(call.func.id), specs))


def _structural_edits(module, plan, options):
    """只有声明了适配器的插件才可把已登记描述符的变更升级为类替换。"""
    specs = options.get("live_descriptors")
    if not specs or not options.get("refresh"):
        return plan.edits
    if not any(
        len(e.parents) == 1 and any(isinstance(getattr(n, "value", None), ast.Call) for n in (e.before, e.after))
        for e in plan.edits
    ):
        return plan.edits
    namespace = vars(module).copy()
    for edit in plan.edits:
        if isinstance(edit.after, (ast.ImportFrom, ast.Import)):
            try:
                namespace[edit.name] = _import_value(edit.after)
            except ValueError:
                continue  # 正式替换阶段报告具体导入位置。
    targets = {e.parents[0] for e in plan.edits if len(e.parents) == 1
               and any(_descriptor(getattr(n, 'value', None), namespace, specs) for n in (e.before, e.after))}
    if not targets:
        return plan.edits
    # 只有需要换类的少数事务才解析完整类体，普通方法更新仍使用预编译的小补丁。
    def classes(data):
        return {n.name: n for n in ast.parse(data).body if isinstance(n, ast.ClassDef) and n.name in targets}

    old, new = classes(unpack_source(plan.previous)), classes(plan.source)
    edits = []
    for edit in plan.edits:
        if not edit.parents or edit.parents[0] not in targets:
            edits.append(edit)
            continue
        key = edit.parents[0]
        if key in new:
            node = new.pop(key)
            edits.append(_Edit((), key, old[key], node))
    return edits


def _tuple_field_type(node, module):
    """手工还原内置类型标注，不执行模块自定义的下标运算或延迟注解。"""
    if isinstance(node, ast.Name):
        import builtins

        if node.id in {"str", "bytes", "bool", "int", "float", "object", "list", "dict", "tuple", "set", "frozenset"}:
            value = vars(builtins)[node.id]
            if vars(module).get(node.id, value) is value:
                return value
    if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
        base = _tuple_field_type(node.value, module)
        if base in (list, dict, tuple, set, frozenset):
            args = node.slice.elts if isinstance(node.slice, ast.Tuple) else (node.slice,)
            return types.GenericAlias(base, tuple(_tuple_field_type(arg, module) for arg in args))
    raise ValueError("新增元组字段只支持未遮蔽的内置类型标注")


def _new_tuple(item, undo):
    from typing import NamedTuple

    node = item.after
    fields = []
    doc, body = _doc(node.body)
    for stmt in body:
        if not isinstance(stmt, ast.AnnAssign) or not stmt.simple or stmt.value is not None:
            raise ValueError("新增 NamedTuple 只支持无默认值的字段声明")
        fields.append((stmt.target.id, _tuple_field_type(stmt.annotation, item.module)))
    result = NamedTuple(node.name, fields)
    result.__module__ = item.module.__name__
    if doc is not None:
        result.__doc__ = _doc_value(doc)
    _install(item, result, undo)


def _new_type(item, codes, undo):
    """支持无基类的普通辅助类和清单登记的直接基类。禁止任意装饰器和类体调用。"""
    module, node = item.module, item.after
    name = module.__name__.split(".")[1]
    options = bundled()[name]["system_services"]
    allowed = options.get("live_type_bases", ())
    plain = not node.bases and item.before is None
    if (node.decorator_list or node.keywords or node.type_params
            or not plain and (len(node.bases) != 1 or not isinstance(node.bases[0], ast.Name))
            or node.name.startswith("__")
            or (item.before is None and node.name in vars(module))):
        raise ValueError(f"不能在线创建该类型 {node.name}")
    base = object if plain else vars(module).get(node.bases[0].id)
    if not plain and not _registered(base, allowed):
        from typing import NamedTuple

        if base is NamedTuple and item.before is None:
            return _new_tuple(item, undo)
        raise ValueError(f"新类型的基类未登记 {node.name}")
    if item.before is not None:
        previous = item.previous_type
        if (not isinstance(previous, type) or previous is not vars(module).get(node.name)
                or previous.__module__ != module.__name__ or previous.__qualname__ != node.name
                or previous.__bases__ != (base,) or previous.__subclasses__()):
            raise ValueError(f"旧类型的归属或继承关系不支持自动替换 {node.name}")
    descriptors = options.get("live_descriptors", ())
    reserved = set()
    for stmt in _doc(node.body)[1]:
        if isinstance(stmt, ast.Pass):
            continue
        if isinstance(stmt, ast.Assign) and _key(stmt):
            field = _key(stmt)[0]
            call = stmt.value
            if plain and field == "__slots__" and field not in reserved:
                slots = _literal(call)
                if type(slots) is not tuple or any(
                    type(s) is not str or not s.isidentifier() or s.startswith("__") for s in slots
                ):
                    raise ValueError("辅助类只允许普通字段名组成的槽位元组")
                reserved.add(field)
                continue
            if field.startswith("__") or field in reserved:
                raise ValueError("类体声明遮蔽已有名称")
            if not plain and _descriptor(call, vars(module), descriptors):
                if call.keywords or any(not isinstance(arg, ast.Name) or arg.id in vars(module)
                                        or arg.id in reserved or arg.id not in ("str", "int", "float", "bool", "object", "bytes", "list", "dict", "tuple")
                                        for arg in call.args) or call.func.id in reserved:
                    raise ValueError("描述符仅支持未遮蔽的内置类型参数")
            elif not plain and isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "frozenset":
                if any(isinstance(n, ast.Name) and n.id in reserved for n in ast.walk(call)):
                    raise ValueError("类体声明遮蔽已有名称")
                _declaration(module, call, field)
            else:
                _literal(call)
            reserved.add(field)
            continue
        if not isinstance(stmt, ast.FunctionDef) or stmt.decorator_list or stmt.type_params or stmt.name in reserved:
            raise ValueError("新增类型只支持普通方法及已登记的声明")
        reserved.add(stmt.name)
        if stmt.name.startswith("__") and stmt.name != "__init__" and not (
            plain and stmt.name in {"__len__", "__iter__", "__contains__", "__getitem__", "__bool__"}
        ):
            raise ValueError("新增类型不支持特殊方法")
        for value in (*stmt.args.defaults, *stmt.args.kw_defaults):
            if value is not None:
                _literal(value)
    namespace = {}
    code = codes.get((node.name, node.lineno))
    if code is None:
        code = compile(ast.Module(body=[node], type_ignores=[]), module.__file__, "exec", dont_inherit=True)
    exec(code, vars(module), namespace)
    _install(item, namespace[node.name], undo)


_LRU_TYPE = type(lru_cache()(lambda: None))


def _cache_decorator(item, node):
    """缓存工厂只允许标准库或本插件清单登记的原函数，只传入有界整数。"""
    if item.owner is not item.module or not isinstance(node, ast.FunctionDef) or len(node.decorator_list) != 1:
        return None
    call = node.decorator_list[0]
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name) or call.args:
        return None
    factory = vars(item.module).get(call.func.id)
    if factory is lru_cache:
        keys = {"maxsize"}
    elif type(factory) is types.FunctionType and isinstance(factory.__module__, str):
        plugin = item.module.__name__.split(".")[1]
        options = bundled()[plugin]["system_services"]
        origin = f"{factory.__module__}:{factory.__name__}"
        source = sys.modules.get(factory.__module__)
        if (
            not factory.__module__.startswith(f"plugins.{plugin}.")
            or origin not in options.get("live_cache_decorators", ())
            or type(source) is not types.ModuleType
            or vars(source).get(factory.__name__) is not factory
        ):
            return None
        keys = {"maxsize", "max_bytes"}
    else:
        return None
    if {arg.arg for arg in call.keywords} != keys:
        return None
    options = {arg.arg: _literal(arg.value) for arg in call.keywords}
    for key, value in options.items():
        limit = 65536 if key == "maxsize" else 64 * 1024 * 1024
        if type(value) is not int or not 0 <= value <= limit:
            raise ValueError(f"缓存参数无效 {key}")
    return factory, options


def _cache_clear(item, fn):
    if type(fn) is _LRU_TYPE:
        return fn.cache_clear
    if type(fn) is types.FunctionType and "cache_clear" in vars(fn):
        binding = _cache_decorator(item, item.before)
        clear = vars(fn)["cache_clear"]
        if (
            binding
            and binding[0] is not lru_cache
            and type(clear) is types.FunctionType
            and clear.__globals__ is fn.__globals__ is binding[0].__globals__
        ):
            return clear
    return None


def _replace(item: Change, codes, undo, *, previous_globals=None):
    owner, name, before, after = item.owner, item.name, item.before, item.after
    if isinstance(after, ast.ClassDef):
        if before is None or _schema(before) == _schema(after):
            return _new_type(item, codes, undo)
        from drifox_zero.live import rebuild

        previous = vars(owner)[name]
        if (not isinstance(previous, type) or previous.__module__ != owner.__name__
                or previous.__qualname__ != name or vars(previous).get("LIVE_SCHEMA") != _schema(before)):
            raise ValueError(f"运行时类与迁移基线不符 {name}")
        namespace = {}
        # 只执行明确要求重建的类，保留方法指向原模块的 globals 和新类的 __class__ 闭包。
        exec(codes[name, after.lineno], vars(owner), namespace)
        candidate = namespace[name]
        if not isinstance(candidate, type) or vars(candidate).get("LIVE_SCHEMA") != _schema(after):
            raise TypeError(f"迁移类声明无效 {name}")
        rebuild(previous, candidate, undo)
        _set(undo, owner, name, candidate)
        return
    if name == "__doc__" and isinstance(before or after, ast.Expr):
        current = vars(owner).get(name)
        old_doc = _doc_value(before)
        if current == old_doc or (
            isinstance(current, str) and old_doc is not None and inspect.cleandoc(current) == inspect.cleandoc(old_doc)
        ):
            new_doc = _doc_value(after)
            _set(undo, owner, name, inspect.cleandoc(new_doc) if new_doc is not None else None)
        return
    if (
        isinstance(owner, type)
        and "__dataclass_fields__" in vars(owner)
        and (isinstance(before, ast.AnnAssign) or isinstance(after, ast.AnnAssign))
    ):
        raise _DataclassFieldChanged(f"数据类字段变化，需要重新装载 {owner.__qualname__}.{name}")
    if after is None:
        _withdraw(item, undo)
        return
    if isinstance(after, (ast.ImportFrom, ast.Import)):
        _install(item, _import_value(after), undo)
        return
    if isinstance(after, (ast.Assign, ast.AnnAssign)):
        if name.startswith("__") or after.value is None:
            raise ValueError(f"不可在线更换描述符 {name}")
        # 只改类型标注时保留同一个运行中缓存或锁，不重新执行右侧表达式。
        if isinstance(before, (ast.Assign, ast.AnnAssign)) and before.value and ast.compare(before.value, after.value):
            return
        if before is None and owner is item.module and isinstance(after.value, ast.Call):
            from drifox_zero.application import _Link, link

            call = after.value
            if (
                isinstance(call.func, ast.Name) and vars(owner).get(call.func.id) is link
                and len(call.args) == 1 and not call.keywords
                and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str)
            ):
                # _loaded 已校验模块文件。不能直接调 link()：那会绑定到加载器的内核身份。
                plugin = owner.__name__.split(".")[1]
                _install(item, _Link(call.args[0].value, plugin), undo)
                return
        if before is None and isinstance(owner, type) and isinstance(after.value, ast.Call):
            event = _service_descriptor(item, after.value)
            if event is not None:
                _install(item, event, undo)
                return
        if before is not None and (
            not isinstance(before, (ast.Assign, ast.AnnAssign))
            or before.value is None
            or vars(owner).get(name) != _declaration(item.module, before.value, name)
        ):
            raise ValueError(f"运行时已更改 {name}，保留当前值")
        _install(item, _declaration(item.module, after.value, name), undo)
        return
    if not isinstance(after, (ast.FunctionDef, ast.AsyncFunctionDef)) or (
        before is not None and not isinstance(before, (ast.FunctionDef, ast.AsyncFunctionDef))
    ):
        raise ValueError(f"无法替换非函数定义 {name}")
    qualname = name if owner is item.module else f"{owner.__qualname__}.{name}"
    # 同一属性的 getter 和 setter 有相同的限定名。用声明行区分，包含装饰器起始行。
    first = after.decorator_list[0].lineno if after.decorator_list else after.lineno
    code = codes[qualname, first]
    cache = None
    if after.decorator_list and (before is None or not before.decorator_list):
        cache = _cache_decorator(item, after)
    if before is None:
        wrapper = cache[0](**cache[1]) if cache else None
        if len(after.decorator_list) == 1 and isinstance(decorator := after.decorator_list[0], ast.Name):
            local = vars(item.module)
            if isinstance(owner, type) and decorator.id not in vars(owner) and decorator.id not in local:
                wrapper = {"classmethod": classmethod, "staticmethod": staticmethod}.get(decorator.id)
            elif owner is item.module or decorator.id not in vars(owner):
                # 只接受标准库原函数。包装器持有原生成器，后续保存仍由 unwrap 原位更新。
                factory = local.get(decorator.id)
                if factory is contextmanager and code.co_flags & inspect.CO_GENERATOR:
                    wrapper = contextmanager
                elif factory is asynccontextmanager and code.co_flags & inspect.CO_ASYNC_GENERATOR:
                    wrapper = asynccontextmanager
        if (after.decorator_list and wrapper is None) or code.co_freevars not in ((), ("__class__",)):
            raise ValueError(f"不能在线创建带装饰器或闭包的方法 {qualname}")
        closure = (types.CellType(owner),) if code.co_freevars else None
        reference = fn = types.FunctionType(code, vars(item.module), name, closure=closure)
        _install(item, wrapper(fn) if wrapper else fn, undo)
    else:
        fn = vars(owner)[name]
        unwrap_cache = False
        if type(before) is not type(after):
            raise ValueError(f"方法类型发生变化 {qualname}")
        if not _same(before.decorator_list, after.decorator_list):
            unwrap_cache = (
                not after.decorator_list
                and owner is item.module
                and type(fn) in (types.FunctionType, _LRU_TYPE)
                and vars(fn).get("__drifox_added_cache__") is True
                and _cache_clear(item, fn) is not None
            )
            if not (name.startswith("_") and previous_globals is None and (cache or unwrap_cache)):
                raise ValueError(f"方法装饰器发生变化 {qualname}")
        if isinstance(fn, (classmethod, staticmethod)):
            fn = fn.__func__
        if isinstance(fn, property):
            key = _key(after)
            if key is None:
                raise ValueError(f"无法识别属性 {qualname}")
            fn = {"setter": fn.fset, "deleter": fn.fdel}.get(key[1], fn.fget)
        if before.decorator_list and (clear := _cache_clear(item, fn)) is not None:
            if previous_globals is not None:
                raise ValueError(f"会话存续时不能跨版本共用函数缓存 {qualname}")
            # 试载和回滚都可能调用同一参数，不能把候选结果留给旧代码。
            undo.callback(clear)
            undo.after_commit(clear)
            clear()
        fn = inspect.unwrap(fn)
        if not isinstance(fn, types.FunctionType) or fn.__globals__ is not vars(item.module):
            raise ValueError(f"{qualname} 由外部实现，不能替换")
        reference = fn
        if previous_globals is not None:
            from ._versions import preserve

            fn = preserve(fn, undo, previous_globals)
        else:
            fn = getattr(fn, "__drifox_dispatch__", fn)
        old_code = fn.__code__
        if (old_code.co_freevars, old_code.co_qualname) != (code.co_freevars, code.co_qualname):
            raise _ClosureChanged(f"闭包结构发生变化 {qualname}")
        # 无星号参数时也可追加可选位置参数，但不得把旧的可选参数变成必填或截走 *args。
        added = max(0, code.co_kwonlyargcount - old_code.co_kwonlyargcount)
        extra = max(0, code.co_argcount - old_code.co_argcount)
        if (
            extra and (code.co_kwonlyargcount or code.co_flags & (inspect.CO_VARARGS | inspect.CO_VARKEYWORDS))
            or _signature(old_code) != _signature(code, extra_keywords=added, extra_args=extra)
            or any(value is None for value in after.args.kw_defaults[old_code.co_kwonlyargcount :])
            or len(before.args.defaults) + extra > len(after.args.defaults)
            or any(old is not None and new is None for old, new in zip(before.args.kw_defaults, after.args.kw_defaults))
        ):
            raise _CallbackSignatureChanged(f"回调参数或执行方式发生变化 {qualname}")
        # 保持函数身份。宿主已保存的回调和已连接的绑定方法无需重新订阅。
        _set(undo, fn, "__code__", code)
        if cache is not None:
            # 旧的直接引用依旧指向已修补的原函数，后续模块查找通过新缓存。
            wrapped = cache[0](**cache[1])(fn)
            wrapped.__drifox_added_cache__ = True
            _install(item, wrapped, undo)
        elif unwrap_cache:
            _install(item, fn, undo)
    if before is None or not ast.compare(before.args, after.args):
        _set(undo, fn, "__defaults__", tuple(_default(item.module, v) for v in after.args.defaults) or None)
        kw = {
            param.arg: _default(item.module, value)
            for param, value in zip(after.args.kwonlyargs, after.args.kw_defaults)
            if value is not None
        }
        _set(undo, fn, "__kwdefaults__", kw or None)
        if reference is not fn:
            _set(undo, reference, "__signature__", inspect.signature(fn))


def _module_name(name, directory, path):
    parts = path.relative_to(directory).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(("plugins", name, *parts))


def during_turn(name, paths):
    """回合中只允许独立新增运行时服务。缺项交给契约检查，不能撤掉既有绑定。"""
    entry = root() / "plugins" / name / "services/__init__.py"
    if set(paths) != {entry} or _retry.get(entry.parent.parent, set()) - {entry}:
        return False
    previous = _sources.get(entry)
    if previous is None:
        return False
    with _prepare_lock:
        plan = _prepared.get(entry)
    if plan is None or plan.previous is not previous or not plan.entry_code:
        return False
    return plan.extension


def _entry_extension(previous, source):
    # 只有新增的直接声明可在回合内通过。拒绝把已有动作替换成其它回调后沿用旧实现。
    from drifox_zero import turns

    if previous is None or not turns.active() or len(source) > 65536:
        return False

    def split(data):
        tree = ast.parse(data)
        registrations = {}
        for node in ast.walk(tree):
            if not isinstance(node, ast.Expr) or not isinstance(call := node.value, ast.Call):
                continue
            if (not isinstance(call.func, ast.Attribute) or call.func.attr != "provide"
                    or not isinstance(call.func.value, ast.Name) or call.func.value.id != "services"
                    or len(call.args) != 2 or call.keywords):
                continue
            key, callback = call.args
            if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                continue
            if not isinstance(callback, ast.Name) and not (
                isinstance(callback, ast.Lambda) and not callback.args.defaults and not callback.args.kw_defaults
            ):
                continue
            if key.value in registrations:
                return None, {}
            registrations[key.value] = node
        removed = set(registrations.values())
        for parent in ast.walk(tree):
            for field in ("body", "orelse", "finalbody"):
                statements = getattr(parent, field, None)
                if isinstance(statements, list):
                    setattr(parent, field, [item for item in statements if item not in removed])
        return tree, registrations

    old, before = split(unpack_source(previous))
    new, after = split(source)
    return (old is not None and new is not None and ast.compare(old, new)
            and all(ast.compare(before[key], after[key]) for key in before.keys() & after.keys()))


def _prepare_entry(path, previous, source, compiler=None):
    # 入口单独试载，不需要为整个模块计算逐项替换计划。
    code = compiler(source, str(path)) if compiler else compile(source, str(path), "exec", dont_inherit=True)
    return _Prepared(previous, source, pack_source(source), (), {}, time.monotonic() + 10,
                     entry_code=code, extension=_entry_extension(previous, source))


# 仅独立编译解释器使用。宿主回调可修改 AST，宿主本地分析不得共享语法树。
_worker_trees: dict[tuple[Path, bytes], tuple[float, ast.Module]] = {}


def _check_removals(tree, edits):
    # 整个候选模块只扫描一次。其它类也可能经类名或对象访问刚撤回的类属性。
    removed = {
        e.name for e in edits if e.after is None and _private_declaration(e.name, e.before, member=bool(e.parents))
    }
    if not removed:
        return
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            used = node.id
        elif isinstance(node, ast.Attribute):
            used = node.attr
        elif isinstance(node, ast.Constant) and type(node.value) is str:
            used = node.value
        else:
            continue
        if used in removed:
            raise _StructureRejected(f"移除的私有声明仍在使用 {used}", "definition_in_use", node.lineno)


def _analyze(path, module_name, previous, source, old, *, tree_cache=None):
    if path.name == "__init__.py" and module_name.split(".")[2:] == ["services"]:
        return _prepare_entry(path, previous, source)
    tree = ast.parse(source, str(path))
    compiled = compile(tree, str(path), "exec", dont_inherit=True)
    package = module_name if path.name == "__init__.py" else module_name.rpartition(".")[0]
    lines = decode_source(old).split("\n"), decode_source(source).split("\n")
    before = None
    if tree_cache is not None:
        # 连续保存同一大模块时，上次候选才可能是这次基线。回滚、跳版均以实际旧字节为准。
        cached = tree_cache.pop((path, old), None)
        tree_cache.clear()
        if cached and cached[0] > time.monotonic():
            before = cached[1]
        if len(source) <= 256 * 1024:
            tree_cache[path, source] = (time.monotonic() + 10, tree)
    if before is None:
        before = ast.parse(old, str(path))
    try:
        edits = tuple(_diff(module_name, package, before.body, tree.body, lines=lines))
        _check_removals(tree, edits)
    except ValueError as exc:
        # 仅缓存纯语法比较的结论，不缓存运行时归属检查。避免失败后主线程再次解析整份大模块。
        return _Prepared(
            previous,
            source,
            pack_source(source),
            (),
            {},
            time.monotonic() + 10,
            rejection=str(exc),
            rejection_detail=getattr(exc, "detail", ""),
            rejection_line=getattr(exc, "line", None),
        )
    # 只保留要替换的方法。嵌套函数已在父代码的 co_consts 中，避免把整份模块带回主线程。
    wanted = set()
    for edit in edits:
        node = edit.after
        if isinstance(node, _functions):
            first = node.decorator_list[0].lineno if node.decorator_list else node.lineno
            wanted.add((".".join((*edit.parents, edit.name)), first))
    codes = {key: code for key, code in _codes(compiled) if key in wanted} if wanted else {}
    for edit in edits:
        if isinstance(node := edit.after, ast.ClassDef):
            codes[edit.name, node.lineno] = compile(
                ast.Module(body=[node], type_ignores=[]), str(path), "exec", dont_inherit=True
            )
    return _Prepared(previous, source, pack_source(source), edits, codes, time.monotonic() + 10)


def _preparation_paths(directory, paths, retry, manifest, scan_imports):
    # 修复其中一个文件会重试整个事务，旧批次的其它文件也要在后台准备。
    # _retry 按批整体替换。先处理新通知，历史路径只能使用剩余预算。
    held = ()
    pending = list(paths)
    if retry and len(retry) <= _MAX_EVENTS:
        from ._reload_groups import deferred_batches

        held = deferred_batches(directory, paths, retry, manifest, _sources)
        pending.extend(sorted(retry.difference(paths, *held))[: _MAX_EVENTS - len(pending)])
    if len(pending) > _MAX_FILES:
        # 批量保存经常夹带未改动的小文件。优先比较上次快照较大的模块，不为排序增加磁盘访问。
        changed = set(paths)
        pending.sort(key=lambda path: (path not in changed, -len(_sources.get(path, b"")), path))
    yield from pending
    if not retry and len(pending) == 1:
        # 独立编译大文件可能跨过下一次保存。用剩余预算再核对一次完整字节，
        # 同秒等长改写也能在后台补编译。命中原计划只读不编译，连续写入不循环等待。
        path = pending[0]
        with _prepare_lock:
            plan = _prepared.get(path)
        if plan and len(plan.source) >= 128 * 1024:
            yield path
        return
    # 监听线程预热分组所需的导入名。仅复用本轮已读字节，正式提交仍重新核对文件和事务边界。
    if (retry or len(paths) > 1) and (held or manifest.get("reload_groups")):
        from ._reload_groups import partition

        batch = set(paths).union(retry or ())
        if 1 < len(batch) <= _MAX_EVENTS:
            with _prepare_lock:
                prepared = _prepared.copy()
            groups, _ = partition(
                directory,
                batch,
                manifest.get("reload_groups", {}),
                _sources,
                _BATCH_BYTES,
                deferred=held,
                prepared=prepared,
                scan=scan_imports,
            )
            if held and len(groups) == 1:
                # 新版导入可能使原先独立的事务重新合并。只在此时补齐待修复文件，
                # 与首轮共用读取、编译和缓存限额，避免在提交线程补解析整批旧文件。
                yield from sorted(set().union(*held), key=lambda path: (-len(_sources.get(path, b"")), path))


def prepare_changes(name, directory, paths, *, analyze=None, scan_imports=None) -> bool:
    """在监听线程比较并预编译。仅整批共享源码与已提交版本完全相同时返回 True。"""
    if not paths or len(paths) > _MAX_EVENTS:
        return False
    if name != directory.name or name not in bundled() or not trusted_path(directory):
        return False
    directory = directory.resolve()
    epoch = _epoch
    identical = {}
    remaining = _BATCH_BYTES
    retry = _retry.get(directory)
    read_budget = _MAX_FILES * _MAX_BYTES
    slots = _MAX_FILES
    for path in _preparation_paths(directory, paths, retry, bundled()[name], scan_imports):
        if not slots or not read_budget:
            continue  # 仍要走完分组检查，避免主线程重复解析导入。
        try:
            if path.suffix != ".py" or path.is_symlink():
                continue
            path = path.resolve(strict=True)
            if not path.is_relative_to(directory):
                continue
            # 同一路径复核时，只有最后一次成功读到的内容可用于消重。
            identical.pop(path, None)
            previous = _sources.get(path)
            limit = min(_MAX_BYTES, read_budget)
            if previous is None or not path.is_file() or path.stat().st_size > limit:
                continue
            source = _read_source(path, limit + 1)
            read_budget = max(0, read_budget - len(source))
            if len(source) > limit:
                continue
            with _prepare_lock:
                cached = _prepared.get(path)
            if cached and cached.previous is previous and cached.source == source and cached.expires > time.monotonic():
                slots -= 1
                remaining = max(0, remaining - len(source))
                continue
            old = unpack_source(previous)
            if old == source:
                if not path.is_relative_to(directory / "services"):
                    identical[path] = previous
                continue
            size = max(len(old), len(source))
            if size > min(_MAX_BYTES, remaining):
                continue
            remaining -= size
            slots -= 1
            try:
                plan = (analyze or _analyze)(path, _module_name(name, directory, path), previous, source, old)
            except SyntaxError as exc:
                plan = _Prepared(previous, source, b"", (), {}, time.monotonic() + 10, exc.args)
            if plan is None:
                continue
            with _prepare_lock:
                if epoch is not _epoch or _sources.get(path) is not previous:
                    continue
                _prepared.pop(path, None)
                while _prepared and (
                    len(_prepared) >= _MAX_FILES
                    or sum(len(p.source) for p in _prepared.values()) + len(source) > _BATCH_BYTES
                ):
                    del _prepared[next(iter(_prepared))]
                _prepared[path] = plan
        except Exception:
            # 未导入模块不需要符合在线替换规则，语法错误和路径异常由正式事务统一报告。
            logger.debug("跳过源码预处理 %s", path, exc_info=True)
    # 回退到旧内容可能是用户在修复失败的批次。事务忙、待重试、基线换代均保留通知。
    if retry or len(identical) != len(paths) or not _lock.acquire(blocking=False):
        return False
    try:
        return (
            epoch is _epoch
            and directory not in _retry
            and _receipts.get(name, {}).get("state") != "retained"
            and all(_sources.get(path) is previous for path, previous in identical.items())
        )
    finally:
        _lock.release()


def _plan(name, directory, paths, record, checked):
    changes, snapshots = [], {}
    used = {}
    reload_entry = False
    candidate = None
    for path in sorted(paths):
        if path.suffix == ".py" and path.is_symlink():
            raise PermissionError(f"不能通过符号链接替换源码 {path.name}")
        path = path.resolve()
        if path.suffix != ".py":
            continue
        if not path.is_relative_to(directory):
            raise PermissionError(f"源码路径超出插件目录 {path}")
        previous = _sources.get(path)
        if previous is None and not path.exists():
            continue
        if not path.exists():
            # 已跟踪的源码被删除（如临时副本）：不读磁盘、不中断整批，也不丢弃旧基线。
            # 删除被提交后不再留在待重试路径里；文件重新出现时仍按旧基线正常比较更新。
            with _prepare_lock:
                _prepared.pop(path, None)
            continue
        source = _read_source(path)
        if checked and source != checked.get(path):
            raise RuntimeError(f"分组后源码再次改变 {path.name}")
        with _prepare_lock:
            plan = _prepared.get(path)
            if plan and (plan.previous is not previous or plan.source != source or plan.expires <= time.monotonic()):
                del _prepared[path]
                plan = None
            if plan:
                used[path] = plan
        old = None
        if plan is None:
            old = unpack_source(previous) if previous is not None else None
            if old == source:
                continue
        elif plan.syntax is not None:
            record["prepared"] += 1
            raise SyntaxError(*plan.syntax)
        # 同秒等长保存仍会命中时间戳字节码。运行中已打补丁的模块在下次启动也要读到新版。
        if not getattr(sys, "frozen", False):
            try:
                cache = Path(cache_from_source(str(path)))
                if not cache.parent.is_symlink() and cache.parent.resolve().is_relative_to(directory):
                    cache.unlink(missing_ok=True)
            except OSError:
                logger.warning("无法清除旧字节码 %s", path)
        if path.is_relative_to(directory / "services"):
            reload_entry = True
        module_name = _module_name(name, directory, path)
        if path == directory / "services/__init__.py":
            if plan is None or plan.entry_code is None:
                plan = _prepare_entry(path, previous, source)
            else:
                record["prepared"] += 1
            candidate = plan
            snapshots[path] = plan.snapshot
            continue
        module = sys.modules.get(module_name)
        if module is None:
            # 入口单独试载，未导入的代码保留惰性加载。
            if plan is None:
                compile(source, str(path), "exec", dont_inherit=True)
            snapshots[path] = plan.snapshot if plan else pack_source(source)
            continue
        if not module.__file__ or Path(module.__file__).resolve() != path or module.__name__ != module_name:
            raise ImportError(f"插件源码位置发生变化 {path}")
        if previous is None:
            raise RuntimeError(f"没有 {path.name} 的旧版本，无法安全更新现有对象")
        if plan is None:
            assert old is not None
            plan = _analyze(path, module_name, previous, source, old)
        else:
            record["prepared"] += 1
        if plan.rejection:
            record.update(file=str(path.relative_to(directory)), reason="incompatible_structure")
            if plan.rejection_detail:
                record["reason_detail"] = plan.rejection_detail
            if plan.rejection_line is not None:
                record["line"] = plan.rejection_line
            raise ValueError(plan.rejection)
        snapshots[path] = plan.snapshot
        for edit in _structural_edits(module, plan, bundled()[name]["system_services"]):
            try:
                bound = edit.bind(module)
            except ValueError as exc:
                record.update(
                    file=str(path.relative_to(directory)),
                    line=getattr(edit.after or edit.before, "lineno", None),
                    symbol=".".join((*edit.parents, edit.name))[:128],
                    reason=getattr(exc, "detail", "") or "definition_rejected",
                )
                raise
            changes.append((bound, plan.codes))
    # 整批检查通过后再消费计划。后续插件回调能接触 AST，故一旦交给回调就不可复用。
    # 期间保存的新版本由下次提交处理。
    if used:
        with _prepare_lock:
            for path, plan in used.items():
                if _prepared.get(path) is plan:
                    del _prepared[path]
    return _order_imports(changes, directory, record), snapshots, reload_entry, candidate


def _order_imports(changes, directory, record):
    """同批新增或更新的导出须先于 from 导入安装，保留其余定义及模块内的原顺序。"""
    if len(changes) < 2 or not any(isinstance(item.after, ast.ImportFrom) for item, _ in changes):
        return changes
    from graphlib import CycleError, TopologicalSorter

    modules, exports = {}, set()
    for change in changes:
        item = change[0]
        module = item.module.__name__
        modules.setdefault(module, []).append(change)
        if item.owner is item.module:
            # 先撤回同批删除的旧导出，避免新调用方静默绑定到已撤销的对象。
            exports.add((module, item.name))
    if len(modules) < 2:
        return changes
    order = TopologicalSorter()
    for module, edits in modules.items():
        order.add(module)
        for item, _ in edits:
            node = item.after
            if isinstance(node, ast.ImportFrom) and (node.module, node.names[0].name) in exports:
                order.add(module, node.module)
    try:
        return [change for module in order.static_order() for change in modules[module]]
    except CycleError as exc:
        cycle = set(exc.args[1])
        edge = next(
            item
            for item, _ in changes
            if item.module.__name__ in cycle and isinstance(item.after, ast.ImportFrom) and item.after.module in cycle
        )
        record.update(
            file=Path(edge.module.__file__).resolve().relative_to(directory).as_posix(),
            line=getattr(edge.after, "lineno", None),
            symbol=edge.name[:128],
            reason="import_cycle",
        )
        raise _StructureRejected("本批新增导入存在循环依赖", "import_cycle") from exc


def _finish_stage(record, stage=None):
    """以毫秒记录提交线程各阶段的墙钟耗时。失败时把回滚计在最后进入的阶段。"""
    now = time.perf_counter_ns()
    started = record.pop("_since")
    record[record["stage"] + "_ms"] = round((now - started) / 1e6, 3)
    if stage is not None:
        record.update(stage=stage, _since=now)


def _refresh_group(name, directory, group, reload, record, epoch, manual, checked):
    started = record["_since"] = time.perf_counter_ns()
    try:
        accepted = _apply_batch(name, directory, group, reload, record, epoch, manual, checked)
        if accepted:
            record.update(state="committed", generation=record["generation"] + 1)
        else:
            record["error_type"] = "RegistrationRejected"
        return accepted
    except Exception as exc:
        record["error_type"] = type(exc).__name__[:64]
        raise
    finally:
        _finish_stage(record)
        record["elapsed_ms"] = round((time.perf_counter_ns() - started) / 1e6, 3)


@contextmanager
def view_transaction(name: str, generation: int):
    """单独重建已发布的视图。持有相同的发布锁，但不重启服务或改写待重试队列。"""
    with _lock:
        if name in _refreshing or name not in bundled() or not bundled()[name]["system_services"].get("refresh"):
            raise RuntimeError("当前视图不可重建")
        if type(generation) is not int or generation != _receipts.get(name, {}).get("generation", 0):
            raise ValueError("源码版本已改变，请重新预览")
        epoch = _epoch
        _refreshing.add(name)
        try:
            with ReloadTransaction() as undo:
                yield undo
                if epoch is not _epoch:
                    raise RuntimeError("视图交接期间宿主已停止")
                undo.commit()
        finally:
            _refreshing.remove(name)


def refresh(name: str, directory: Path, paths, reload=None):
    """默认整批原子提交。显式独立的源码组各有事务，彼此不重试失败的视图回调。"""
    if not trusted_path(directory) or directory.name != name:
        raise PermissionError(f"不可信的服务目录 {directory}")
    directory = directory.resolve()
    with _lock:
        if name in _refreshing:
            raise RuntimeError(f"插件 {name} 的源码更新尚未结束")
        epoch = _epoch
        manual = not paths
        fresh = set(paths or (path for path in _sources if path.is_relative_to(directory)))
        if any(not path.resolve().is_relative_to(directory) for path in fresh):
            raise PermissionError(f"源码路径超出插件目录 {directory}")
        retry = _retry.get(directory)
        pending = fresh.union(retry or ())
        groups, checked = [pending], {}
        if not manual and 1 < len(pending) <= _MAX_EVENTS:
            from ._reload_groups import deferred_batches, partition

            manifest = bundled()[name]
            held = deferred_batches(directory, fresh, retry, manifest, _sources)
            groups, checked = partition(
                directory, pending, manifest.get("reload_groups", {}), _sources, _BATCH_BYTES, deferred=held
            )
        if not manual:
            _retry[directory] = _Pending(groups)
        generation = _receipts.get(name, {}).get("generation", 0)
        _refreshing.add(name)
        applied = set()
        failure = error = None
        record = {}
        try:
            for group in groups:
                if not manual and group.isdisjoint(fresh):
                    continue
                record = {
                    "stage": "source", "state": "retained", "error_type": "", "manual": manual, "prepared": 0,
                    "generation": generation, "views": False, "services": False,
                }
                try:
                    accepted = _refresh_group(name, directory, group, reload, record, epoch, manual, checked)
                except Exception as exc:
                    if epoch is not _epoch or len(groups) == 1:
                        raise
                    error = error or exc
                    accepted = False
                if epoch is not _epoch:
                    raise RuntimeError("源码更新期间宿主已停止")
                if not accepted:
                    failure = failure or record
                    continue
                generation = record["generation"]
                applied.update(group)
                pending = pending - group
                if pending:
                    _retry[directory] = _Pending(g for g in groups if g.isdisjoint(applied))
                else:
                    _retry.pop(directory, None)
            if error is not None:
                raise error
            return failure is None
        finally:
            _refreshing.remove(name)
            if epoch is _epoch and record:
                receipt = failure or record
                if len(groups) > 1:
                    if pending and applied:
                        receipt["state"] = "partial"
                    receipt.update(
                        generation=generation,
                        applied=sorted(p.relative_to(directory).as_posix() for p in applied),
                        pending=sorted(p.relative_to(directory).as_posix() for p in pending),
                    )
                _receipts[name] = receipt


def _apply_batch(name, directory, batch, reload, record, epoch, manual, checked):
    with ReloadTransaction() as undo:
        try:
            changes, snapshots, reload_entry, candidate = _plan(name, directory, batch, record, checked)
        except SyntaxError as exc:
            if exc.filename and Path(exc.filename).is_relative_to(directory):
                record.update(file=str(Path(exc.filename).relative_to(directory)), line=exc.lineno, reason="syntax_error")
            raise
        _finish_stage(record, "definitions")
        record.update(files=len(snapshots), definitions=len(changes))
        from drifox_zero import turns
        from drifox_zero.live import hold_instances, migrate_instances
        from drifox_zero.live_instances import MigrationError

        updates = tuple(item for item, _ in changes)
        handles = hold_instances(updates, undo)

        namespaces = {}
        if bundled()[name]["system_services"].get("turn_bound") and turns.has_sessions():
            from ._versions import protect_globals

            namespaces = protect_globals(changes, undo)
        for item, codes in changes:
            try:
                if isinstance(item.after, (ast.ImportFrom, ast.Import)):
                    _ensure_local_import(item.after, directory, snapshots, undo, set())
                _replace(item, codes, undo, previous_globals=namespaces.get(item.module))
                if isinstance(item.after, _functions) and item.before is not None:
                    undo.metrics["methods_replaced"] += 1
            except Exception as exc:
                node = item.after or item.before
                reason = "definition_rejected"
                if isinstance(exc, _CallbackSignatureChanged):
                    reason = "callback_signature_changed"
                elif isinstance(exc, _DataclassFieldChanged):
                    reason = "dataclass_field_changed"
                elif isinstance(exc, _ClosureChanged):
                    reason = "closure_changed"
                elif isinstance(node, (ast.ImportFrom, ast.Import)):
                    reason = "import_unavailable"
                elif isinstance(getattr(node, "value", None), ast.Call):
                    reason = "unsupported_initializer"
                record.update(file=str(Path(item.module.__file__).resolve().relative_to(directory)),
                              line=getattr(node, "lineno", None), symbol=item.name[:128], reason=reason)
                raise
        action = bundled()[name]["system_services"].get("refresh")
        try:
            if handles:
                migrate_instances(handles, updates, undo)
            if action and changes:
                from drifox_zero.application import _resolve

                _finish_stage(record, "views")
                if _resolve(f"service.{name}:{action}")(updates, undo) is False:
                    raise MigrationError(updates[0], "migration_rejected")
                record["views"] = True
        except MigrationError as exc:
            item = exc.change
            symbol = f"{item.owner.__qualname__}.{exc.field or item.name}" if isinstance(item.owner, type) else item.name
            record.update(file=str(Path(item.module.__file__).resolve().relative_to(directory)),
                          line=getattr(item.after or item.before, "lineno", None), symbol=symbol[:128],
                          reason=exc.reason, validation="failed")
            raise
        from drifox_zero.loaders._entrypoint import check_health

        for module in dict.fromkeys(item.module for item, _ in changes):
            if "__drifox_health__" in vars(module):
                _finish_stage(record, "health")
                check_health(module)
        if epoch is not _epoch:
            raise RuntimeError("源码更新期间宿主已停止")
        # 清单与插件共享源码同批保存时，只重试这一批路径，也必须按最新清单重建服务。
        manifest_changed = directory / ".drifox-plugin/plugin.json" in batch
        if reload_entry or manual or manifest_changed:
            _finish_stage(record, "services")
            if reload is None:
                from drifox_zero.capabilities.bootstrap import ServiceContractError, reload_system

                # 清单也可能改变授权或契约，只有单独保存入口时才复用相同的提供者。
                entry_only = not manual and not manifest_changed and candidate is not None and len(snapshots) == 1
                try:
                    accepted = reload_system(name, _candidate=candidate, _entry_only=entry_only)
                except ServiceContractError as exc:
                    record.update(
                        reason="missing_service", file="services/__init__.py", symbol=exc.cid[:160], surface=exc.surface
                    )
                    raise
            else:
                accepted = reload()
            if not accepted:
                return False
            record["services"] = True
            if epoch is not _epoch:
                raise RuntimeError("服务更新期间宿主已停止")
        _finish_stage(record, "commit")
        for path in snapshots:
            linecache.cache.pop(str(path), None)
        _sources.update(snapshots)
        undo.commit()
        for key in ("modules_loaded", "methods_replaced", "fields_migrated", "instances_checked", "instances_rebuilt", "signals_connected"):
            record[key] = undo.metrics[key]
        record["validation"] = "passed" if record["instances_checked"] or record["instances_rebuilt"] else "not_applicable"
        logger.info("插件 %s 已更新 %d 份源码，替换 %d 项定义", name, len(snapshots), len(changes))
        return True
