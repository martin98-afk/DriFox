#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""check_plugin_imports.py — 插件内跨模块 import 的符号级自检。

为什么存在：插件会在函数体里做延迟 import（`register_ui` 里的 `from .store import x`），
这类符号漂移 `python -m py_compile` 查不出来（语法合法），`validate_plugins.py` 也查不出
（它只校验结构与 manifest），只有宿主真实加载那一行时才炸成
`ImportError: cannot import name 'x' from 'ui_plugin_<plugin>.store'`。
2026-11 实测：store.py 重构删掉 get_plugin_data_dir，ui/__init__.py 的延迟 import 留着，
插件直接加载失败。

检查插件内相对导入，另查禁用的 UI 依赖、内嵌包与构建脚本。不会执行插件。

用法：
    python scripts/check_plugin_imports.py <插件目录>
    python scripts/check_plugin_imports.py <插件目录> --quiet

退出码：0 全部符号可解析 / 1 存在缺失符号 / 2 路径不合法
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path


def top_level_names(tree: ast.Module, *, exclude: ast.ImportFrom | None = None) -> set[str]:
    """模块顶层可见名字：定义、赋值、导入（含再导出）、带注解赋值。"""
    names: set[str] = set()
    for node in tree.body:
        if node is exclude:
            continue
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
                elif isinstance(target, (ast.Tuple, ast.List)):
                    names.update(e.id for e in target.elts if isinstance(e, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.ImportFrom):
            names.update(a.asname or a.name for a in node.names)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".")[0])
    return names


def module_file(base: Path, modpath: tuple[str, ...]) -> Path | None:
    """把相对 import 的模块路径解析成文件。"""
    target = base.joinpath(*modpath)
    for cand in (target.with_suffix(".py"), target / "__init__.py"):
        if cand.is_file():
            return cand
    return None


# 同时覆盖发行包、模块、拆词拼写与平台 wheel。迁移说明可在文档正文中保留。
_FORBIDDEN_UI = re.compile(
    r"(?<![a-z0-9])(?:(?:py(?:qt|side)[256]?[-_.]*)?q?fluent[-_.]*widgets?(?:[-_.]*pro)?|qfw)(?![a-z])",
    re.IGNORECASE,
)
_SOURCE_SUFFIXES = {".py", ".pyw", ".pyi", ".spec", ".ui", ".qrc", ".qss", ".sh", ".bat", ".ps1", ".cmd"}
_REQUIREMENT_SUFFIXES = {".toml", ".lock", ".cfg", ".ini", ".in", ".txt", ".yaml", ".yml"}


def check_ui_dependencies(root: Path) -> list[str]:
    """静态扫描，检查源码、清单、依赖列表和打包目录，不执行导入。"""
    problems = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part in {".git", "__pycache__", ".venv", "node_modules"} for part in relative.parts):
            continue
        if _FORBIDDEN_UI.search(path.name):
            problems.append(f"{relative}: 禁止随包分发旧 UI 库")
            continue
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        manifest = path.name == "plugin.json"
        if not (manifest or suffix in _SOURCE_SUFFIXES | _REQUIREMENT_SUFFIXES or path.name == "Pipfile"):
            continue
        source = path.read_text(encoding="utf-8-sig", errors="replace")
        if manifest:
            try:
                data = json.loads(source)
            except json.JSONDecodeError as exc:
                problems.append(f"{relative}:{exc.lineno}: 清单 JSON 无效")
                continue
            if isinstance(data, dict):
                source = json.dumps([data.get("dependencies"), data.get("deps")], ensure_ascii=False)
        for line_no, line in enumerate(source.splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            if _FORBIDDEN_UI.search(line):
                where = "dependencies/deps" if manifest else str(line_no)
                problems.append(f"{relative}:{where}: 禁用的 UI 依赖，请迁移到 PyQt5 和 app.plugins.sdk")
                break
    return problems


def check(plugin_dir: Path) -> list[str]:
    py_files = sorted(p for p in plugin_dir.rglob("*.py") if "__pycache__" not in p.parts)
    problems = check_ui_dependencies(plugin_dir)
    trees = {}
    for path in py_files:
        if any(
            part in {".git", ".venv", "node_modules", "deps", "_vendor"} for part in path.relative_to(plugin_dir).parts
        ):
            continue  # 第三方包仍查禁用依赖，不按插件自身的相对导入约定检查
        try:
            trees[path] = ast.parse(path.read_text(encoding="utf-8-sig"))
        except (SyntaxError, UnicodeError) as exc:
            problems.append(f"{path.relative_to(plugin_dir)}: {exc}")
    exports = {p: top_level_names(t) for p, t in trees.items()}

    for path, tree in trees.items():
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or not node.level:
                continue
            # level=1 指当前文件的父包；node.module 为空表示 `from . import x`
            base = path.parent
            for _ in range(node.level - 1):
                base = base.parent
            mod = tuple(node.module.split(".")) if node.module else ()
            target = module_file(base, mod) if mod else base / "__init__.py"
            if target is None or target not in exports:
                problems.append(
                    f"{path.relative_to(plugin_dir).as_posix()}:{node.lineno} "
                    f"相对模块不存在: from {'.' * node.level}{node.module or ''} import ..."
                )
                continue
            # 包入口里的 from . import x 不能靠这条 import 自己证明 x 已存在。
            available = top_level_names(tree, exclude=node) if target == path else exports[target]
            for alias in node.names:
                if alias.name == "*":
                    continue
                if not mod and module_file(base, (alias.name,)) in exports:
                    continue
                if alias.name not in available:
                    problems.append(
                        f"{path.relative_to(plugin_dir).as_posix()}:{node.lineno} "
                        f"from {'.' * node.level}{node.module or ''} import {alias.name} "
                        f"→ {target.name} 顶层没有该名字"
                    )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="相对 import 与禁用 UI 依赖自检")
    parser.add_argument("plugin_dir", type=Path)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    if not args.plugin_dir.is_dir():
        print(f"[error] 不是目录: {args.plugin_dir}")
        return 2

    problems = check(args.plugin_dir.resolve())
    if not problems:
        if not args.quiet:
            print(f"[OK] {args.plugin_dir.name}: 相对导入及禁用 UI 依赖检查通过")
        return 0

    print(f"[FAIL] {args.plugin_dir.name}: {len(problems)} 处导入或依赖问题")
    for line in problems:
        print(f"  - {line}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
