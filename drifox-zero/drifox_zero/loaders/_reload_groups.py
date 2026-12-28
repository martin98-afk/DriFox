"""只在随包插件明确声明的独立源码之间划分事务。清单不明时保留原子性。"""

import ast
import zlib
from importlib.util import resolve_name

from ._source_file import read_source


def _imports(tree, package):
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
        elif isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in {
            "__import__",
            "import_module",
            "exec",
            "eval",
        }:
            raise ValueError("无法确认动态加载的边界")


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
    names = manifest.get("reload_independent_saves")
    declarations = manifest.get("reload_groups")
    if not retry or not fresh or not isinstance(names, list) or not isinstance(declarations, dict):
        return ()
    try:
        _, _, named = _declared_groups(directory, declarations)
        members = next((group for key, group in named.items() if key in names and group.issuperset(fresh)), None)
        if not members:
            return ()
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


def partition(directory, batch, declarations, snapshots, limit, *, deferred=()):
    """顺着已声明成员的旧版与候选导入闭包合并事务，包括本次没有编辑的中间文件。"""
    if not isinstance(declarations, dict) or len(batch) < 2:
        return [batch], {}
    try:
        linked, modules, _ = _declared_groups(directory, declarations)
        held = set().union(*deferred)
        active = batch - held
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
            if path not in snapshots:
                return [batch], {}
            previous = zlib.decompress(snapshots[path])
            current = previous
            if path in batch:
                current = candidates[path] = read_source(path, limit + 1, confined=True)
            limit -= max(len(previous), len(current))
            if limit < 0:
                return [batch], {}
            trees = [ast.parse(previous)]
            if current != previous:
                try:
                    trees.append(ast.parse(current))
                except SyntaxError:
                    # 此版本不可能执行，保留其已发布版的所有依赖。修复后重新核验。
                    pass
            for tree in trees:
                for target in _imports(tree, packages[path]):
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
