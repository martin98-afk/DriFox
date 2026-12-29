"""通用服务清单、能力及源码检查。读取声明，不执行受检插件。"""

from __future__ import annotations

import ast
import json
import re
from difflib import get_close_matches
from pathlib import Path


def suggest(token: str, index: dict) -> str:
    closest = get_close_matches(token, index, n=1, cutoff=0.65)
    return f"，是否想写 {closest[0]}？" if closest else ""


def generate_types(index: dict, language: str, *, stable=()) -> str:
    """按分发包当前版本生成可导入的静态类型，避免手写能力 ID 与操作名。"""
    if language not in {"python", "typescript"}:
        raise ValueError("类型输出支持 python 或 typescript")
    groups = {"CapabilityId": list(index)}
    if stable:
        groups["StableSdkSymbol"] = sorted(stable)
    for cid, entry in index.items():
        for key in ("actions", "queries"):
            if values := entry["contract"].get(key):
                prefix = "".join(word.title() for word in re.split("[^a-zA-Z0-9]+", cid))
                groups[prefix + ("Action" if key == "actions" else "Query")] = values
    lines = ["from typing import Literal\n"] if language == "python" else []
    for name, values in groups.items():
        if not values:
            lines.append(f"{name} = Never" if language == "python" else f"export type {name} = never;")
            if language == "python":
                lines.insert(0, "from typing import Never")
            continue
        literals = [json.dumps(value) for value in values]
        if language == "python":
            lines.append(f"{name} = Literal[\n    " + ",\n    ".join(literals) + ",\n]")
        else:
            lines.append(f"export type {name} =\n  | " + "\n  | ".join(literals) + ";")
    return "\n".join(lines)


def _check_file(path, directory, entrypoints, check_imports, errors):
    from ..loaders._source_file import read_source

    relative = path.relative_to(directory).as_posix()
    try:
        source = read_source(path)
        tree = ast.parse(source, filename=relative)
        # 语法树分析不能发现函数外的 return 等编译阶段错误。
        compile(tree, relative, "exec", dont_inherit=True)
    except SyntaxError as exc:
        errors.append(f"{relative}:{exc.lineno or 1} 语法错误 {exc.msg}")
        return
    except (OSError, ValueError, RecursionError) as exc:
        errors.append(f"{relative} 无法检查 {type(exc).__name__}")
        return
    if entrypoints:
        names = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        names.update(
            alias.asname or alias.name for node in tree.body if isinstance(node, ast.ImportFrom) for alias in node.names
        )
        if not names.intersection(entrypoints):
            errors.append(f"{relative} 缺少同步入口 {' 或 '.join(entrypoints)}")
    if check_imports:
        check_imports(tree, relative, errors)


def check_plugin(
    directory: Path, index=None, *, components_policy=None, check_imports=None, allow_system=False
) -> dict:
    """默认只检查服务。宿主可再提供组件入口、导入规则及分发包授权。"""
    from ..capabilities import catalog
    from ..capabilities.metadata import _service_entry, read_manifest
    from ..contracts.manifest_schema import validate_manifest
    from ..plugin_deps import PLUGIN_NAME_RE
    from ..version_gate import check_api_version, check_host_version

    directory = Path(directory)
    index = index or {}
    raw = read_manifest(directory)
    data, warnings = validate_manifest(raw, fallback_name=directory.name)
    name = data.get("name")
    errors = []
    if not isinstance(raw.get("name"), str) or not raw["name"].strip():
        errors.append("请在 plugin.json 中声明插件名称 name")
    elif not isinstance(name, str) or not PLUGIN_NAME_RE.fullmatch(name) or ".." in name:
        errors.append("插件名无效")
    elif name != directory.name:
        errors.append(f"清单名称 {name} 与目录名 {directory.name} 不一致")
    if "system_services" in data and not allow_system:
        errors.append("用户插件不能声明 system_services")
    for gate in (check_api_version, check_host_version):
        valid, reason = gate(data)
        if not valid:
            errors.append(reason)
    caps = data.get("capabilities", [])
    if "capabilities" in raw and not isinstance(raw["capabilities"], list):
        errors.append("capabilities 必须是数组")
    if "capabilities" not in data:
        warnings.append("建议显式列出 capabilities，未申请能力时填写 []")
    if any(not isinstance(item, str) or not item.strip() for item in caps):
        errors.append("capabilities 项必须为非空字符串")
        caps = [item for item in caps if isinstance(item, str) and item.strip()]
    for bad in catalog.unknown_declared(caps):
        errors.append(f"未知能力 {bad}{suggest(bad, index)}")
    contracts = data.get("service_contracts", {})
    if not isinstance(contracts, dict):
        errors.append("service_contracts 必须是对象")
    else:
        for cid, spec in contracts.items():
            if catalog.service_owner(cid) != name or cid not in caps:
                errors.append(f"服务契约需要本插件的精确授权 {cid}")
            elif _service_entry(name, cid, spec, caps, "user") is None:
                errors.append(f"服务契约格式无效 {cid}")
    components = data.get("components", {})
    if not isinstance(components, dict):
        errors.append("components 必须是对象")
        components = {}
    if "node_local" in data:
        from ..node import validate_modules

        try:
            validate_modules(data)
        except ValueError as exc:
            errors.append(str(exc))
    if "frontend" in data:
        from ..frontend import Frontend

        try:
            Frontend(directory.resolve(strict=True), data["frontend"])
        except (ValueError, OSError) as exc:
            errors.append(f"frontend 资源无效 {exc}")
        if "service_process" in data:
            errors.append("前端资源由进程内服务发布")
    if components_policy is None:
        if components.get("services", True) is not True:
            errors.append("请启用 services 组件")
        components_policy = {}
    if "service_process" in data:
        from types import SimpleNamespace

        from drifox_zero.loaders.process_service import Supervisor

        if {c for c, enabled in components.items() if enabled} != {"services"}:
            errors.append("独立服务只能声明 services 组件")
        if "ui_process" in data or "ui_worker" in data:
            errors.append("独立服务不能混用 UI 进程模式")
        try:
            supervisor = Supervisor(SimpleNamespace(name=name, path=directory, manifest=data))
            if supervisor.stdio is not None:
                entry_path = directory / "services" / supervisor.stdio.entry
                if not entry_path.is_file() or entry_path.is_symlink() or entry_path.stat().st_nlink != 1:
                    errors.append("需要普通的跨语言入口 services/" + supervisor.stdio.entry)
            if missing := sorted(set(supervisor.ids) - set(caps)):
                errors.append("独立服务缺少授权 " + ", ".join(missing))
        except (ValueError, PermissionError) as exc:
            errors.append(str(exc))
    entries = {"services": ("apply", "register_services"), **components_policy}
    if "service_process" in data:
        entries["services"] = ("register_services",)
    if isinstance(data.get("service_process"), dict) and "stdio" in data["service_process"]:
        entries["services"] = ()
    if "system_services" in data:
        entries["services"] = ("register_system",)
    for component, enabled in components.items():
        if component not in entries:
            warnings.append(f"未知组件 {component}")
        if type(enabled) is not bool:
            errors.append(f"components.{component} 必须是布尔值")
    checked = 0
    for component in sorted(entries):
        entrypoints = entries[component]
        if entrypoints is None:
            continue
        folder = directory / component
        entry = folder / "__init__.py"
        if folder.is_symlink():
            errors.append(f"{component} 目录不能是符号链接")
            continue
        if (
            entrypoints
            and components.get(component, component == "services" and not components_policy) is True
            and not entry.is_file()
            and (component == "services" or f"{component}_process" not in data)
        ):
            errors.append(f"缺少 {component}/__init__.py")
        for path in sorted(folder.rglob("*.py")):
            _check_file(path, directory, entrypoints if path == entry else (), check_imports, errors)
            checked += 1
    return {"ok": not errors, "name": name, "files": checked, "errors": errors, "warnings": warnings}


def service_index(directories):
    """只读选中目录的精确服务声明，缺少可选契约时仍显示 ID。"""
    from ..capabilities.catalog import service_owner
    from ..capabilities.metadata import _service_entry, read_manifest

    index = {}
    for directory in directories:
        manifest = read_manifest(directory)
        caps = manifest.get("capabilities", [])
        contracts = manifest.get("service_contracts", {})
        for cid in caps:
            if service_owner(cid) == directory.name:
                entry = _service_entry(directory.name, cid, contracts.get(cid, {}), caps, "project")
                if entry:
                    index[cid] = entry
    return dict(sorted(index.items()))


def inspect_project(path: Path, dependencies=()) -> dict:
    from ..capabilities.catalog import service_owner
    from ..capabilities.metadata import read_manifest
    from ..plugin_deps import normalize_declared

    paths = [*dependencies, path]
    index = service_index(paths)
    plugins = []
    for directory in paths:
        data = read_manifest(directory)
        stdio = data.get("service_process", {}).get("stdio", {})
        plugins.append(
            {
                "name": directory.name,
                "version": data.get("version", "0.0.0"),
                "runtime": stdio.get("runtime", "python"),
                **({"frontend": data["frontend"]} if "frontend" in data else {}),
                "dependencies": [
                    dep.name for dep in normalize_declared(data, directory.name).values() if not dep.optional
                ],
                "uses": [cid for cid in data.get("capabilities", []) if service_owner(cid) not in ("", directory.name)],
                "services": [item for item in index.values() if item["owner"] == directory.name],
            }
        )
    return {"ok": True, "target": path.name, "plugins": plugins}


def single_operation(path):
    from ..project import ServiceDependencyError

    ids = service_index([path])
    if len(ids) != 1:
        raise ServiceDependencyError("请指定操作名，可用 inspect 查看目标插件声明的服务")
    return next(iter(ids)).split(":", 1)[1]
