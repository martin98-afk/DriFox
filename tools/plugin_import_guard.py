"""检查插件边界和独立引擎的标准库依赖。传入 --strict 时越界返回 1。"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

_SKIP_DIRS = {"__pycache__", "deps", "skills", "examples", "node_modules"}


@dataclass
class Report:
    violations: dict[str, int] = field(default_factory=dict)
    by_plugin: dict[str, dict[str, int]] = field(default_factory=dict)
    locations: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def add(self, plugin: str, module: str, location: str) -> None:
        self.violations[module] = self.violations.get(module, 0) + 1
        bucket = self.by_plugin.setdefault(plugin, {})
        bucket[module] = bucket.get(module, 0) + 1
        self.locations.append(f"{location}  {module}")


def classify(module: str, *, is_system: bool = False) -> bool:
    """清单中的 type 不授予任何跨插件导入权。"""
    return module.partition(".")[0] not in {"app", "plugins", "main", "cli"}


def _manifest(root: Path, plugin: str) -> dict:
    for folder in (".drifox-plugin", ".claude-plugin"):
        path = root / "plugins" / plugin / folder / "plugin.json"
        if path.is_file():
            try:
                data = json.loads(path.read_bytes())
            except OSError, ValueError:
                return {}
            return data if isinstance(data, dict) else {}
    return {}


def plugin_type(root: Path, plugin: str) -> str:
    kind = _manifest(root, plugin).get("type")
    return kind if isinstance(kind, str) else "user"


def _literal(node, constants):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _literal(node.left, constants), _literal(node.right, constants)
        if left is not None and right is not None:
            return left + right
    return None


def _imports(tree):
    """同时检查直接导入、常量动态导入和绕过导入系统直接取模块的情况。"""
    names = {"import_module", "__import__"}
    writers = set()
    constants = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in {"importlib", "builtins"}:
            names.update(alias.asname for alias in node.names if alias.name in names and alias.asname)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if (
                isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Attribute)
                and node.value.func.attr == "local_interfaces"
            ):
                writers.add(node.targets[0].id)
            elif (value := _literal(node.value, constants)) is not None:
                constants[node.targets[0].id] = value
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                yield node, name.name
        elif isinstance(node, ast.ImportFrom):
            yield node, "." * node.level + (node.module or "")
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in writers:
            source = node.args[1].value if len(node.args) > 1 and isinstance(node.args[1], ast.Constant) else None
            if (
                isinstance(source, str)
                and source.startswith(".")
                and not source.startswith("...")
                and all(map(str.isidentifier, source.lstrip(".").split(".")))
            ):
                yield node, source
            else:
                yield node, None
        elif isinstance(node, ast.Call) and node.args:
            fn = node.func
            if (isinstance(fn, ast.Name) and fn.id in names) or (
                isinstance(fn, ast.Attribute)
                and (
                    fn.attr in names
                    or (fn.attr == "get" and isinstance(fn.value, ast.Attribute) and fn.value.attr == "modules")
                )
            ):
                if name := _literal(node.args[0], constants):
                    yield node, name
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
            if isinstance(node.value, ast.Attribute) and node.value.attr == "modules":
                if name := _literal(node.slice, constants):
                    yield node, name


def _services(tree):
    """检查通过内核服务接口静态访问的能力，包括导入时改名的调用。"""
    bindings = {}
    constants = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in {"drifox_zero.sdk", "drifox_zero.application"}:
            bindings.update(
                (alias.asname or alias.name, alias.name)
                for alias in node.names
                if alias.name in {"use", "link", "service", "caps_for"}
            )
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if (value := _literal(node.value, constants)) is not None:
                constants[node.targets[0].id] = value
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        direct = bindings.get(node.func.id) if isinstance(node.func, ast.Name) else None
        via_pool = isinstance(node.func, ast.Attribute) and node.func.attr in {
            "use",
            "service",
            "link",
            "caps_for",
            "provide",
            "publish_service",
            "get_service",
        }
        if direct or via_pool:
            method = node.func.attr if isinstance(node.func, ast.Attribute) else direct
            for arg in node.args if method == "use" else node.args[:1]:
                cid = _literal(arg, constants)
                if cid and cid.startswith("service."):
                    yield node, cid


def _inspect(report: Report, base: Path, path: Path, *, engine: bool) -> None:
    relative = path.relative_to(base)
    owner = "drifox_zero" if engine else relative.parts[0]
    depth = len(relative.parts) - 1 + int(engine)
    try:
        tree = ast.parse(path.read_bytes(), str(path))
    except (SyntaxError, ValueError, OSError) as exc:
        report.errors.append(f"{path}  {exc}")
        return
    if not engine:
        grants = None
        for node, cid in _services(tree):
            if grants is None:
                grants = _manifest(base.parent, owner).get("capabilities") or ()
            if cid not in grants:
                report.add(owner, cid, f"{path}:{node.lineno} 未声明运行时依赖")
    for node, module in _imports(tree):
        if module is None:
            report.errors.append(f"{path}:{node.lineno} 模块接口需要插件内相对路径字面量")
            continue
        if module.startswith("."):
            allowed = len(module) - len(module.lstrip(".")) <= depth
        elif engine:
            allowed = module.partition(".")[0] in sys.stdlib_module_names | {"drifox_zero"}
        else:
            allowed = classify(module)
            if isinstance(node, (ast.Call, ast.Subscript)) and module.startswith(f"plugins.{owner}."):
                # 旧的按文件加载器没有包上下文，仅可引用插件自己的辅助模块。
                allowed = True
        if not allowed:
            report.add(owner, module, f"{path}:{node.lineno}")


def scan(root: Path) -> Report:
    report = Report()
    for base, engine in ((root / "plugins", False), (root / "drifox-zero/drifox_zero", True)):
        for path in sorted(base.rglob("*.py")):
            if engine or not _SKIP_DIRS.intersection(path.relative_to(base).parts[1:-1]):
                _inspect(report, base, path, engine=engine)
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args(argv)
    report = scan(args.root)
    for line in [*report.locations, *report.errors]:
        print(line)
    print(f"[plugin-import-guard] 越界 {sum(report.violations.values())} 处，无法解析 {len(report.errors)} 个文件")
    return int(args.strict and bool(report.violations or report.errors))


if __name__ == "__main__":
    sys.exit(main())
