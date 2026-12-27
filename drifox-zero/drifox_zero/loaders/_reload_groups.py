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
                if alias.name == "*":
                    raise ValueError("无法确认星号导入的边界")
                yield f"{base}.{alias.name}"
        elif isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in {
            "__import__", "import_module", "exec", "eval",
        }:
            raise ValueError("无法确认动态加载的边界")


def partition(directory, batch, declarations, snapshots, limit):
    """显式同组、旧版或候选有导入关系的文件必须同进退。返回分组及实际检查过的候选字节。"""
    if not isinstance(declarations, dict) or len(batch) < 2:
        return [batch], {}
    groups = {}
    modules = {}
    owners = {}
    for group, files in declarations.items():
        if not isinstance(files, list):
            return [batch], {}
        members = set()
        for file in files:
            if not isinstance(file, str) or file in owners:
                return [batch], {}
            owners[file] = group
            members.add(directory / file)
        if members & batch:
            groups[group] = members & batch

    if len(groups) < 2 or set().union(*groups.values()) != batch:
        return [batch], {}
    for path in batch:
        if (path not in snapshots or path.is_symlink() or path.suffix != ".py"
                or path.name == "__init__.py" or path.is_relative_to(directory / "services")):
            return [batch], {}
        module = ".".join(("plugins", directory.name, *path.relative_to(directory).with_suffix("").parts))
        modules[module] = path

    candidates = {}
    linked = {path: paths for paths in groups.values() for path in paths}
    try:
        for module, path in modules.items():
            previous = zlib.decompress(snapshots[path])
            current = candidates[path] = read_source(path, limit + 1)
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
                for target in _imports(tree, module.rpartition(".")[0]):
                    other = modules.get(target)
                    if other is None or linked[path] is linked[other]:
                        continue
                    merged = linked[path] | linked[other]
                    for member in merged:
                        linked[member] = merged
    except (OSError, ValueError, ImportError, SyntaxError, RecursionError):
        return [batch], {}
    return [linked[path] for path in sorted(batch) if path == min(linked[path])], candidates
