"""只在随包插件明确声明的独立源码之间划分事务。清单不明时保留原子性。"""

import ast
from hashlib import sha256
from importlib.util import resolve_name
from threading import Lock

from ._source_file import read_source
from ._source_snapshot import unpack_source


def _imports(tree, package):
    writers = set()
    if package.endswith(".services"):
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Assign)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Attribute)
                and node.value.func.attr == "local_interfaces"
            ):
                writers.update(target.id for target in node.targets if isinstance(target, ast.Name))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            yield base
            for alias in node.names:
                if alias.name == "*" or (base, alias.name) in {
                    ("importlib", "import_module"),
                    ("builtins", "__import__"),
                }:
                    raise ValueError("无法确认间接导入的边界")
                yield f"{base}.{alias.name}"
        elif writers and isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in writers:
            from drifox_zero.capabilities.contributions import local_module_path

            if len(node.args) < 2 or not isinstance(node.args[1], ast.Constant):
                raise ValueError("模块接口需要字面量相对路径")
            target = resolve_name(local_module_path(node.args[1].value), package)
            yield target.rpartition(".")[0]
            yield target
        elif isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in {
            "__import__",
            "import_module",
            "exec",
            "eval",
        }:
            raise ValueError("无法确认动态加载的边界")


# 只存静态导入名，不保留源码、语法树、模块或异常。候选与基线都按完整内容和包名区分。
_dependencies = {}
_guard = Lock()
_UNRESOLVED = object()


def _remember_targets(key, value):
    with _guard:
        if len(_dependencies) >= 128 and key not in _dependencies:
            _dependencies.pop(next(iter(_dependencies)))
        _dependencies[key] = value


def scan_imports(source, package):
    """只提取同一插件的依赖，不导入目标模块。"""
    prefix = ".".join(package.split(".")[:2]) + "."
    tree = ast.parse(source)
    return frozenset(name for name in _imports(tree, package) if name.startswith(prefix))


def _targets(source, package, scan=None):
    key = package, sha256(source).digest()
    with _guard:
        cached = _dependencies.get(key)
    if cached is _UNRESOLVED:
        raise ValueError("无法确认导入的边界")
    prefix = ".".join(package.split(".")[:2]) + "."
    if cached is not None:
        return frozenset(prefix + short for short in cached)
    try:
        names = (scan or scan_imports)(source, package)
    except ValueError, ImportError:
        # 间接或动态导入必须整批提交。记住这个结论，避免主线程重复解析监听线程刚检查过的源码。
        _remember_targets(key, _UNRESOLVED)
        raise
    # 去掉每项重复的插件前缀，让大模块的导入表也能放入原有预算。
    if len(names) <= 256 and sum(map(len, names)) - len(prefix) * len(names) <= 8192:
        _remember_targets(key, tuple(name[len(prefix) :] for name in names))
    return names


def _module_name(directory, path):
    relative = path.relative_to(directory)
    if (
        path.suffix != ".py"
        or path.name == "__init__.py"
        or relative.parts[0] == "services"
        or not all(part.isidentifier() for part in relative.with_suffix("").parts)
    ):
        raise ValueError("必须为普通源码模块")
    return ".".join(("plugins", directory.name, *relative.with_suffix("").parts))


def _declared_groups(directory, declarations):
    groups, modules, named = {}, {}, {}
    for name, files in declarations.items():
        if not isinstance(files, list):
            raise ValueError("源码组需要文件列表")
        members = named[name] = set()
        for filename in files:
            if not isinstance(filename, str):
                raise ValueError("源码路径必须是字符串")
            path = directory / filename
            if path in groups or path.relative_to(directory).as_posix() != filename:
                raise ValueError("无法唯一确定源码组成员")
            members.add(path)
            groups[path] = members
            modules[_module_name(directory, path)] = path
    return groups, modules, named


def deferred_batches(directory, fresh, retry, manifest, snapshots):
    """独立保存只重试本组。之前一起失败的文件不能因这次只保存其中一个就被拆开。"""
    names = manifest.get("reload_independent_saves", [])
    declarations = manifest.get("reload_groups", {})
    if not retry or not fresh or not isinstance(names, list) or not isinstance(declarations, dict):
        return ()
    try:
        _, _, named = _declared_groups(directory, declarations)
        members = next((group for key, group in named.items() if key in names and group.issuperset(fresh)), None)
        if not members:
            # 显式选择后，未分组模块的单独保存也可推迟其它失败批次。已分组的仍遵循组声明。
            if manifest.get("reload_independent_modules") is not True or len(fresh) != 1:
                return ()
            path = next(iter(fresh))
            if path not in snapshots or any(path in group for group in named.values()):
                return ()
            _module_name(directory, path)
            members = {path}
        held = []
        for group in getattr(retry, "batches", (retry,)):
            if group.isdisjoint(members):
                held.append(group)
            elif not members.issuperset(group):
                return ()
        # 只有已跟踪的普通模块可以留待下次重试，清单、服务、包入口始终参与事务。
        for group in held:
            for path in group:
                if path not in snapshots:
                    return ()
                _module_name(directory, path)
        return tuple(held)
    except ValueError:
        return ()


def partition(directory, batch, declarations, snapshots, limit, *, deferred=(), prepared=None, scan=None):
    """顺着已声明成员的旧版与候选导入闭包合并事务，包括本次没有编辑的中间文件。"""
    if not isinstance(declarations, dict) or len(batch) < 2:
        return [batch], {}
    try:
        linked, modules, _ = _declared_groups(directory, declarations)
        held = set().union(*deferred)
        active = batch - held
        if held and len(active) == 1 and (single := next(iter(active))) not in linked:
            linked[single] = {single}
            modules[_module_name(directory, single)] = single
        if not active.issubset(linked) or (not held and batch.issubset(linked[next(iter(batch))])):
            return [batch], {}
        for path in held:
            modules[_module_name(directory, path)] = path
        packages = {path: name.rpartition(".")[0] for name, path in modules.items()}
        todo = set().union(*(linked[path] for path in active))
        visited, candidates = set(), {}
        while todo:
            path = todo.pop()
            visited.add(path)
            snapshot = snapshots.get(path)
            if snapshot is None:
                return [batch], {}
            previous = unpack_source(snapshot)
            current = previous
            if path in batch:
                if prepared is None:
                    current = read_source(path, limit + 1, confined=True)
                elif path in prepared:
                    current = prepared[path].source
                else:
                    return [batch], {}
                candidates[path] = current
            limit -= max(len(previous), len(current))
            if limit < 0:
                return [batch], {}
            dependencies = [_targets(previous, packages[path], scan)]
            if current != previous:
                try:
                    dependencies.append(_targets(current, packages[path], scan))
                except SyntaxError:
                    # 此版本不可能执行，保留其已发布版的所有依赖。修复后重新核验。
                    pass
            for targets in dependencies:
                for target in targets:
                    other = modules.get(target)
                    if other is None:
                        continue
                    if other in held or not linked[other].isdisjoint(held):
                        # 独立组的旧版或候选依赖待修复的组，必须重试整个事务。
                        return [batch], {}
                    if linked[path] is linked[other]:
                        continue
                    todo.update(linked[other] - visited)
                    merged = linked[path] | linked[other]
                    for member in merged:
                        linked[member] = merged
    except OSError, ValueError, ImportError, SyntaxError, RecursionError:
        return [batch], {}

    result = list(deferred)
    remaining = set(active)
    while remaining:
        group = linked[min(remaining)] & batch
        result.append(group)
        remaining.difference_update(group)
    return result, candidates
