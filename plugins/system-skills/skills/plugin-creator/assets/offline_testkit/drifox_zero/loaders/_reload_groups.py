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


def _declared_groups(directory, declarations):
    groups, modules = {}, {}
    for files in declarations.values():
        if not isinstance(files, list):
            raise ValueError("源码组需要文件列表")
        members = set()
        for filename in files:
            if not isinstance(filename, str):
                raise ValueError("源码路径必须是字符串")
            path = directory / filename
            relative = path.relative_to(directory)
            if (
                path in groups
                or relative.as_posix() != filename
                or path.suffix != ".py"
                or path.name == "__init__.py"
                or relative.parts[0] == "services"
                or not all(part.isidentifier() for part in relative.with_suffix("").parts)
            ):
                raise ValueError("无法唯一确定源码组成员")
            members.add(path)
            groups[path] = members
            modules[".".join(("plugins", directory.name, *relative.with_suffix("").parts))] = path
    return groups, modules


def partition(directory, batch, declarations, snapshots, limit):
    """顺着已声明成员的旧版与候选导入闭包合并事务，包括本次没有编辑的中间文件。"""
    if not isinstance(declarations, dict) or len(batch) < 2:
        return [batch], {}
    try:
        linked, modules = _declared_groups(directory, declarations)
        if not batch.issubset(linked) or batch.issubset(linked[next(iter(batch))]):
            return [batch], {}
        packages = {path: name.rpartition(".")[0] for name, path in modules.items()}
        todo = set().union(*(linked[path] for path in batch))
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
                    if other is None or linked[path] is linked[other]:
                        continue
                    todo.update(linked[other] - visited)
                    merged = linked[path] | linked[other]
                    for member in merged:
                        linked[member] = merged
    except OSError, ValueError, ImportError, SyntaxError, RecursionError:
        return [batch], {}

    result = []
    remaining = set(batch)
    while remaining:
        group = linked[min(remaining)] & batch
        result.append(group)
        remaining.difference_update(group)
    return result, candidates
