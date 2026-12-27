"""随包插件的源码更新。保留正在使用的对象和回调，禁止重新执行模块级初始化。"""

from __future__ import annotations

import ast
import inspect
import re
import linecache
import logging
import sys
import types
import zlib
from contextlib import ExitStack
from dataclasses import dataclass
from importlib.util import cache_from_source, resolve_name
from pathlib import Path
from threading import RLock
from weakref import ReferenceType, WeakKeyDictionary, ref

from drifox_zero.distribution import bundled, root, trusted_path

logger = logging.getLogger(__name__)
_lock = RLock()
_sources: dict[Path, bytes] = {}
_epoch = object()
# 某个文件编译失败后保留整批路径，修好其中一个文件即可再次试载此前未提交的同批改动。
_retry: dict[Path, set[Path]] = {}
_functions = (ast.FunctionDef, ast.AsyncFunctionDef)
# 只允许撤回本轮在线引入的名字，不能删除应用启动时已有的导出。
_introduced = WeakKeyDictionary()
_receipts: dict[str, dict] = {}


def reload_status(name: str) -> dict:
    """每个随包插件只保留最后一次事务，不暴露路径、代码或异常正文。"""
    return _receipts.get(name, {}).copy()


class ReloadTransaction(ExitStack):
    """默认逆序回滚。整批通过后才允许释放上一版资源。"""

    def __init__(self):
        super().__init__()
        self._retire = ExitStack()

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


def track(name: str, directory: Path, *, epoch=None) -> None:
    """在文件监听开始前留存源码。没有源码的冻结分发包只支持替换服务入口。"""
    if name not in bundled() or not trusted_path(directory):
        return
    epoch = _epoch if epoch is None else epoch
    paths = (*bundled()[name].get("reload_paths", {}), "services")
    for item in paths:
        base = directory / item
        files = base.rglob("*.py") if base.is_dir() else (base,)
        for path in files:
            try:
                if path.suffix != ".py" or not path.is_file() or path.is_symlink():
                    continue
                path = path.resolve()
                if not path.is_relative_to(directory.resolve()) or path in _sources:
                    continue
                data = zlib.compress(path.read_bytes(), 1)
                with _lock:
                    if epoch is not _epoch:
                        return
                    _sources.setdefault(path, data)
            except OSError:
                logger.debug("无法留存插件源码 %s", path, exc_info=True)


def track_sources(*, refresh_only: bool = False) -> None:
    epoch = _epoch
    for name, manifest in bundled().items():
        if epoch is not _epoch:
            return
        if not refresh_only or manifest["system_services"].get("refresh"):
            track(name, root() / "plugins" / name, epoch=epoch)


def missed_changes() -> set[Path]:
    """文件监听器接管后补齐之前保存的源码。按内容比较，兼容同秒等长保存。"""
    with _lock:
        initial = tuple(_sources.items())
    changed = set()
    for path, previous in initial:
        try:
            if path.is_symlink() or path.read_bytes() != zlib.decompress(previous):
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
        _sources.clear()
        _retry.clear()
        _introduced.clear()
        _receipts.clear()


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


def _index(nodes):
    result, other = {}, []
    for stmt in nodes:
        key = _key(stmt)
        if key is not None:
            if key in result:
                other.append(result[key])
            result[key] = stmt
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
    # 保留 import、星号导入、future 语句及所有初始化逻辑。普通 from 导入按名字比较，
    # 允许格式化工具把同一来源合并到一行或改为多行。
    bindings, other = {}, []
    for node in nodes:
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
    return bindings, other


def _import_changes(module, old_other, new_other, definitions):
    old, before = _import_map(old_other)
    new, after = _import_map(new_other)
    if not _same(before, after):
        raise ValueError(f"{module.__name__} 的导入或初始化语句改变，需要重新加载插件")
    for name in sorted(old.keys() | new.keys()):
        if old.get(name) == new.get(name):
            continue
        candidates = old.get(name) or new[name]
        if name in definitions or name in old and name in new or len(candidates) != 1 or name.startswith("__"):
            raise ValueError(f"不能在线覆盖已有的名称 {name}")
        level, source, member = candidates[0]
        if level:
            package = module.__package__ or module.__name__.rpartition(".")[0]
            source = resolve_name("." * level + source, package)
        owner = ".".join(module.__name__.split(".")[:2])
        if (source == "plugins" or source.startswith("plugins.")) and not (
            source == owner or source.startswith(owner + ".")
        ):
            raise ValueError("插件间必须通过已声明的服务协作")
        node = ast.ImportFrom(module=source, names=[ast.alias(name=member, asname=name)], level=0)
        yield Change(module, module, name, node if name in old else None, node if name in new else None)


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
    added[name] = ref(value) if isinstance(value, types.FunctionType) else value


def _withdraw(item, undo):
    owner, name = item.owner, item.name
    added = _introduced.get(owner, {})
    if isinstance(item.before, ast.ImportFrom) and name not in added:
        # 原始 from 引用不拥有源对象。只有它仍精确指向已加载模块的原属性时才能撤销。
        expected = _import_value(item.before)
        if name not in vars(owner) or vars(owner)[name] is not expected:
            raise ValueError(f"不能在线删除已重绑定的导入 {name}")
        undo.callback(setattr, owner, name, expected)
        delattr(owner, name)
        return
    expected = added.get(name)
    if isinstance(expected, ReferenceType):
        expected = expected()
    if name not in added or name not in vars(owner) or vars(owner)[name] is not expected:
        raise ValueError(f"不能在线删除原始定义或已重绑定的名称 {name}")
    undo.callback(added.__setitem__, name, added.pop(name))
    undo.callback(setattr, owner, name, expected)
    delattr(owner, name)


def _import_value(node):
    source = sys.modules.get(node.module)
    member = node.names[0].name
    # 不执行任何导入、模块级 __getattr__ 或延迟初始化代码。
    if type(source) is not types.ModuleType or member not in vars(source):
        raise ValueError(f"{node.module}.{member} 未就绪")
    return vars(source)[member]


def _doc(nodes):
    # 只有第一条字符串语句是文档。其它表达式仍按初始化代码检查。
    if nodes and isinstance(nodes[0], ast.Expr):
        value = nodes[0].value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return nodes[0], nodes[1:]
    return None, nodes


def _diff(module, owner, before, after):
    previous_doc, before = _doc(before)
    next_doc, after = _doc(after)
    if sys.flags.optimize < 2 and (
        (previous_doc is None) != (next_doc is None)
        or previous_doc and next_doc and previous_doc.value.value != next_doc.value.value
    ):
        yield Change(module, owner, "__doc__", previous_doc, next_doc)
    old, old_other = _index(before)
    new, new_other = _index(after)
    if not _same(old_other, new_other):
        if owner is not module:
            raise ValueError(f"{owner.__name__} 的初始化语句改变，需要重新加载插件")
        definitions = {key[0] for key in old.keys() | new.keys()}
        for change in _import_changes(module, old_other, new_other, definitions):
            if change.after is None and any(
                isinstance(node, ast.Name) and node.id == change.name for stmt in after for node in ast.walk(stmt)
            ):
                raise ValueError(f"移除的导入仍在使用 {change.name}")
            yield change
    for key in old.keys() - new.keys():
        name, kind = key
        if name not in _introduced.get(owner, {}) or kind == "class" or any(k[0] == name for k in new):
            raise ValueError(f"删除或更换原始定义需要重新加载插件 {name}")
        yield Change(module, owner, name, old[key], None)
    for key, node in new.items():
        name, kind = key
        prev = old.get(key)
        if prev is not None and ast.compare(prev, node):
            continue
        if kind == "class":
            cls = vars(owner).get(name)
            if (
                not isinstance(prev, ast.ClassDef)
                or not isinstance(cls, type)
                or not _same(prev.bases, node.bases)
                or not _same(prev.decorator_list, node.decorator_list)
                or not _same(prev.keywords, node.keywords)
                or not _same(prev.type_params, node.type_params)
            ):
                raise ValueError(f"类的定义或继承关系变化，需重新创建 {name}")
            yield from _diff(module, cls, prev.body, node.body)
        else:
            yield Change(module, owner, name, prev, node)


def _set(undo: ExitStack, owner, name, value):
    if name in vars(owner) or isinstance(owner, types.FunctionType):
        undo.callback(setattr, owner, name, getattr(owner, name))
    else:
        undo.callback(delattr, owner, name)
    setattr(owner, name, value)


def _literal(value):
    """允许声明值更新，禁止把可变的运行时缓存重置成初始状态。"""
    result = ast.literal_eval(value)
    if not isinstance(result, (str, bytes, int, float, complex, bool, tuple, type(None))):
        raise ValueError("有状态对象的初始化不能在线重复执行")
    hash(result)
    return result


def _signature(code, *, extra_keywords=0):
    # 已连接的槽和已保存的回调仍按旧的调用约定使用参数。
    flags = (
        inspect.CO_VARARGS
        | inspect.CO_VARKEYWORDS
        | inspect.CO_GENERATOR
        | inspect.CO_COROUTINE
        | inspect.CO_ASYNC_GENERATOR
    )
    return (
        code.co_argcount,
        code.co_posonlyargcount,
        code.co_kwonlyargcount - extra_keywords,
        code.co_flags & flags,
        code.co_varnames[code.co_posonlyargcount : code.co_argcount + code.co_kwonlyargcount - extra_keywords],
    )


def _declaration(module, node):
    """只构造已知不可变值，不执行模块提供的工厂或任意 AST。"""
    if not isinstance(node, ast.Call):
        return _literal(node)
    target = node.func
    if not node.keywords and isinstance(target, ast.Name) and target.id == "frozenset":
        if vars(module).get(target.id, frozenset) is frozenset:
            if not node.args:
                return frozenset()
            if len(node.args) == 1 and isinstance(node.args[0], (ast.Set, ast.Tuple, ast.List)):
                return frozenset(_literal(v) for v in node.args[0].elts)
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


def _new_event(item, call):
    from drifox_zero.application import _Link

    target = call.func
    if not (isinstance(target, ast.Attribute) and target.attr == "Event" and isinstance(target.value, ast.Name)):
        return None
    provider = vars(item.module).get(target.value.id)
    if type(provider) is not _Link or provider._cid != "service.foundation:dispatch" or call.args or call.keywords:
        return None
    # 通过现有插件授权获取描述符类型，不能用加载器身份，也不调用任意同名属性。
    factory = provider.Event
    if not isinstance(factory, type) or not any(type(v) is factory for v in vars(item.owner).values()):
        raise ValueError("未确认事件描述符类型")
    event = factory()
    event.__set_name__(item.owner, item.name)
    return event


def _replace(item: Change, codes, undo):
    owner, name, before, after = item.owner, item.name, item.before, item.after
    if name == "__doc__" and isinstance(before or after, ast.Expr):
        current = vars(owner).get(name)
        old_doc = before.value.value if before else None
        if current == old_doc or (
            isinstance(current, str) and old_doc is not None and inspect.cleandoc(current) == inspect.cleandoc(old_doc)
        ):
            _set(undo, owner, name, inspect.cleandoc(after.value.value) if after else None)
        return
    if after is None:
        _withdraw(item, undo)
        return
    if isinstance(after, ast.ImportFrom):
        _install(item, _import_value(after), undo)
        return
    if isinstance(after, (ast.Assign, ast.AnnAssign)):
        if name.startswith("__") or after.value is None:
            raise ValueError(f"不可在线更换描述符 {name}")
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
            event = _new_event(item, after.value)
            if event is not None:
                _install(item, event, undo)
                return
        if before is not None and vars(owner).get(name) != _declaration(item.module, before.value):
            raise ValueError(f"运行时已更改 {name}，保留当前值")
        _install(item, _declaration(item.module, after.value), undo)
        return
    qualname = name if owner is item.module else f"{owner.__qualname__}.{name}"
    # 同一属性的 getter 和 setter 有相同的限定名。用声明行区分，包含装饰器起始行。
    first = after.decorator_list[0].lineno if after.decorator_list else after.lineno
    code = codes[qualname, first]
    if before is None:
        if after.decorator_list or code.co_freevars not in ((), ("__class__",)):
            raise ValueError(f"不能在线创建带装饰器或闭包的方法 {qualname}")
        closure = (types.CellType(owner),) if code.co_freevars else None
        fn = types.FunctionType(code, vars(item.module), name, closure=closure)
        _install(item, fn, undo)
    else:
        if type(before) is not type(after) or not _same(before.decorator_list, after.decorator_list):
            raise ValueError(f"方法类型或装饰器发生变化 {qualname}")
        fn = vars(owner)[name]
        if isinstance(fn, (classmethod, staticmethod)):
            fn = fn.__func__
        if isinstance(fn, property):
            fn = {"setter": fn.fset, "deleter": fn.fdel}.get(_key(after)[1], fn.fget)
        fn = inspect.unwrap(fn)
        if not isinstance(fn, types.FunctionType) or fn.__globals__ is not vars(item.module):
            raise ValueError(f"{qualname} 由外部实现，不能替换")
        old_code = fn.__code__
        if (old_code.co_freevars, old_code.co_qualname) != (code.co_freevars, code.co_qualname):
            raise ValueError(f"闭包结构发生变化 {qualname}")
        # 只允许在末尾增加带默认值的仅关键字参数。旧槽位和调用方仍能按原约定调用。
        added = max(0, code.co_kwonlyargcount - old_code.co_kwonlyargcount)
        if (
            _signature(old_code) != _signature(code, extra_keywords=added)
            or any(value is None for value in after.args.kw_defaults[old_code.co_kwonlyargcount :])
            or len(before.args.defaults) > len(after.args.defaults)
            or any(old is not None and new is None for old, new in zip(before.args.kw_defaults, after.args.kw_defaults))
        ):
            raise ValueError(f"回调参数或执行方式发生变化 {qualname}")
        # 保持函数身份。宿主已保存的回调和已连接的绑定方法无需重新订阅。
        _set(undo, fn, "__code__", code)
    if before is None or not ast.compare(before.args, after.args):
        _set(undo, fn, "__defaults__", tuple(map(_literal, after.args.defaults)) or None)
        kw = {
            param.arg: _literal(value)
            for param, value in zip(after.args.kwonlyargs, after.args.kw_defaults)
            if value is not None
        }
        _set(undo, fn, "__kwdefaults__", kw or None)


def _loaded(name, directory, path):
    parts = path.relative_to(directory).with_suffix("").parts
    if parts[-1] == "__init__":
        parts = parts[:-1]
    module = sys.modules.get(".".join(("plugins", name, *parts)))
    if module and Path(module.__file__).resolve() != path:
        raise ImportError(f"插件源码位置发生变化 {path}")
    return module


def _plan(name, directory, paths):
    changes, snapshots = [], {}
    reload_entry = False
    for path in sorted(paths):
        path = path.resolve()
        if path.suffix != ".py":
            continue
        if not path.is_relative_to(directory):
            raise PermissionError(f"源码路径超出插件目录 {path}")
        previous = _sources.get(path)
        if previous is None and not path.exists():
            continue
        source = path.read_bytes()
        if previous is not None and zlib.decompress(previous) == source:
            continue
        # 同秒等长保存仍会命中时间戳字节码。运行中已打补丁的模块在下次启动也要读到新版。
        if not getattr(sys, "frozen", False):
            try:
                Path(cache_from_source(str(path))).unlink(missing_ok=True)
            except OSError:
                logger.warning("无法清除旧字节码 %s", path)
        tree = ast.parse(source, str(path))
        compiled = compile(tree, str(path), "exec", dont_inherit=True)
        snapshots[path] = zlib.compress(source, 1)
        if path.is_relative_to(directory / "services"):
            reload_entry = True
        if path == directory / "services/__init__.py":
            # 入口单独试载，允许修改注册表和依赖。
            continue
        module = _loaded(name, directory, path)
        if module is None:
            # 未导入的代码保留惰性加载。
            continue
        if previous is None:
            raise RuntimeError(f"没有 {path.name} 的旧版本，无法安全更新现有对象")
        old = ast.parse(zlib.decompress(previous), str(path))
        codes = dict(_codes(compiled))
        for item in _diff(module, module, old.body, tree.body):
            changes.append((item, codes))
    return changes, snapshots, reload_entry


def refresh(name: str, directory: Path, paths, reload):
    """先编译整批变更，后提交。任何失败还原原有函数、声明和现有视图。"""
    if not trusted_path(directory) or directory.name != name:
        raise PermissionError(f"不可信的服务目录 {directory}")
    directory = directory.resolve()
    with _lock:
        record = {
            "stage": "source", "state": "retained", "error_type": "", "manual": not paths,
            "generation": _receipts.get(name, {}).get("generation", 0), "views": False, "services": False,
        }
        try:
            accepted = _apply_batch(name, directory, paths, reload, record)
            if accepted:
                record.update(state="committed", stage="commit", generation=record["generation"] + 1)
            else:
                record["error_type"] = "RegistrationRejected"
            return accepted
        except Exception as exc:
            record["error_type"] = type(exc).__name__[:64]
            raise
        finally:
            _receipts[name] = record


def _apply_batch(name, directory, paths, reload, record):
    with ReloadTransaction() as undo:
        manual = not paths
        batch = set(paths or (path for path in _sources if path.is_relative_to(directory)))
        if any(not path.resolve().is_relative_to(directory) for path in batch):
            raise PermissionError(f"源码路径超出插件目录 {directory}")
        batch.update(_retry.get(directory, ()))
        if not manual:
            _retry[directory] = batch
        try:
            changes, snapshots, reload_entry = _plan(name, directory, batch)
        except SyntaxError as exc:
            if exc.filename and Path(exc.filename).is_relative_to(directory):
                record.update(file=str(Path(exc.filename).relative_to(directory)), line=exc.lineno, reason="syntax_error")
            raise
        record.update(files=len(snapshots), definitions=len(changes), stage="definitions")
        for item, codes in changes:
            try:
                _replace(item, codes, undo)
            except Exception:
                node = item.after or item.before
                reason = "definition_rejected"
                if isinstance(node, ast.ImportFrom):
                    reason = "import_unavailable"
                elif isinstance(getattr(node, "value", None), ast.Call):
                    reason = "unsupported_initializer"
                record.update(file=str(Path(item.module.__file__).resolve().relative_to(directory)),
                              line=getattr(node, "lineno", None), symbol=item.name[:128], reason=reason)
                raise
        action = bundled()[name]["system_services"].get("refresh")
        if action and changes:
            from drifox_zero.application import _resolve

            record["stage"] = "views"
            _resolve(f"service.{name}:{action}")(tuple(item for item, _ in changes), undo)
            record["views"] = True
        if reload_entry or manual:
            record["stage"] = "services"
            if not reload():
                return False
            record["services"] = True
        for path in snapshots:
            linecache.cache.pop(str(path), None)
        _sources.update(snapshots)
        _retry.pop(directory, None)
        undo.commit()
        logger.info("插件 %s 已更新 %d 份源码，替换 %d 项定义", name, len(snapshots), len(changes))
        return True
