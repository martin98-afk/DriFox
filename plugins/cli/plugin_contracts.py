"""只读开发工具。读取分发声明与待检查的源码，不导入受检插件。"""

from __future__ import annotations

import ast
import json
from difflib import get_close_matches
from pathlib import Path

from drifox_zero.capabilities import catalog
from drifox_zero.contracts.manifest_schema import validate_manifest
from drifox_zero.distribution import installed, root
from drifox_zero.loaders._source_file import read_source
from drifox_zero.capabilities.metadata import (
    _manifests, _service_entry, capability_index as capability_index, read_manifest,
)
from drifox_zero.plugin_deps import PLUGIN_NAME_RE
from drifox_zero.version_gate import check_api_version, check_host_version


def declarations(cid: str, user_root: Path) -> list[dict]:
    """区分声明来源，包含通配匹配，不推断安装状态和实际调用。"""
    matches = {cid}
    if not catalog.service_owner(cid):
        matches.update(("*", cid.partition(".")[0] + ".*"))
    callers = []
    for source, directory in (("system", root() / "plugins"), ("user", user_root)):
        for name, data in _manifests(directory):
            caps = data.get("capabilities")
            if isinstance(caps, list) and matches.intersection(c for c in caps if isinstance(c, str)):
                callers.append({"name": name, "source": source})
    return callers


def suggest(token: str, index: dict) -> str:
    closest = get_close_matches(token, index, n=1, cutoff=0.65)
    return f"，是否想写 {closest[0]}？" if closest else ""


def _sdk():
    symbols = {"LiveObject", "sdk_stability", "use"}
    stable = set()
    for data in installed().values():
        exports = data["system_services"]
        symbols.update(exports.get("sdk", {}))
        stable.update(exports.get("stable", ()))
    return symbols, stable


def generate_types(index: dict, language: str) -> str:
    """按分发包当前版本生成可导入的静态类型，避免手写能力 ID 与操作名。"""
    _, stable = _sdk()
    groups = {"CapabilityId": list(index), "StableSdkSymbol": sorted(stable)}
    for cid, entry in index.items():
        for key in ("actions", "queries"):
            if values := entry["contract"].get(key):
                prefix = "".join(word.title() for word in cid.split("."))
                groups[prefix + ("Action" if key == "actions" else "Query")] = values
    lines = ["from typing import Literal\n"] if language == "python" else []
    for name, values in groups.items():
        literals = [json.dumps(value) for value in values]
        if language == "python":
            lines.append(f"{name} = Literal[\n    " + ",\n    ".join(literals) + ",\n]")
        else:
            lines.append(f"export type {name} =\n  | " + "\n  | ".join(literals) + ";")
    return "\n".join(lines)


def _check_file(path, directory, entrypoints, symbols, errors):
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
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and not node.level:
            imports = [node.module or ""]
            if node.module == "drifox_zero.sdk":
                for alias in node.names:
                    if alias.name != "*" and alias.name not in symbols:
                        errors.append(f"{relative}:{node.lineno} 未知 SDK 符号 {alias.name}")
        elif isinstance(node, ast.Import):
            imports = [item.name for item in node.names]
        else:
            continue
        for name in imports:
            if name.split(".")[0] == "plugins":
                errors.append(f"{relative}:{node.lineno} 请通过 SDK 或服务访问其他插件")
            if name.lower().startswith("qfluentwidgets"):
                errors.append(f"{relative}:{node.lineno} 请使用原生控件")


def _check_mcp(directory, enabled, errors):
    """核对宿主实际支持的三种 MCP 配置形式；不启动命令、不读取环境变量。"""
    path = directory / ".mcp.json"
    if not path.exists():
        if enabled:
            errors.append("缺少 .mcp.json")
        return
    try:
        raw = read_source(path, 256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise ValueError("MCP 配置超过 256 KiB")
        data = json.loads(raw.decode("utf-8-sig"))
    except json.JSONDecodeError as exc:
        errors.append(f".mcp.json:{exc.lineno}:{exc.colno} JSON 语法错误")
        return
    except (OSError, ValueError, UnicodeError, RecursionError) as exc:
        errors.append(f".mcp.json 无法检查 {type(exc).__name__}")
        return
    if not isinstance(data, dict):
        errors.append(".mcp.json 顶层必须是对象")
        return
    servers = data.get("mcpServers", data)
    if not isinstance(servers, dict):
        errors.append(".mcp.json mcpServers 必须是对象")
        return
    if isinstance(servers.get("Servers"), list):
        entries = [(item.get("name"), item) if isinstance(item, dict) else (None, item)
                   for item in servers["Servers"]]
    else:
        entries = servers.items()
    for name, cfg in entries:
        if not isinstance(name, str) or not name.strip() or not isinstance(cfg, dict):
            errors.append(".mcp.json MCP 服务器必须有非空名称和对象配置")
            continue
        label = f".mcp.json {name}"
        kind = cfg.get("type", "stdio")
        if kind not in ("stdio", "http", "sse"):
            errors.append(f"{label}.type 仅支持 stdio、http、sse")
            continue
        command, url, args = cfg.get("command", ""), cfg.get("url", ""), cfg.get("args", [])
        if not isinstance(command, str) or not isinstance(url, str):
            errors.append(f"{label}.command/.url 必须是字符串")
            continue
        if kind == "stdio" and not command.strip():
            errors.append(f"{label}.command 不能为空")
        elif (kind == "sse" or kind == "http" and not command.strip()) and not url.strip():
            errors.append(f"{label}.url 不能为空")
        if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
            errors.append(f"{label}.args 必须是字符串数组")
            continue
        for incorrect, correct in (
            ("${PLUGIN_ROOT}", "${CLAUDE_PLUGIN_ROOT}"),
            ("${PLUGIN_DATA}", "${CLAUDE_PLUGIN_DATA}"),
        ):
            if any(incorrect in value for value in (command, url, *args)):
                errors.append(f"{label} 不支持 {incorrect}，请使用 {correct}")
        if "enabled" in cfg and type(cfg["enabled"]) is not bool:
            errors.append(f"{label}.enabled 必须是布尔值")
        for key in ("env", "headers"):
            if key in cfg and not isinstance(cfg[key], dict):
                errors.append(f"{label}.{key} 必须是对象")


def check_plugin(directory: Path, index: dict) -> dict:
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
    if "system_services" in data and directory.parent != root() / "plugins":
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
    _check_mcp(directory, components.get("mcp") is True, errors)
    from drifox_zero.loaders.stdio_ui import ViewSpec, uses_stdio_ui

    if uses_stdio_ui(data):
        if components != {"ui": True} or caps:
            errors.append("stdio 界面只能声明 ui 组件和空能力列表")
        try:
            view = ViewSpec.parse(data)
            entry_path = directory / "ui" / view.stdio.entry
            if not entry_path.is_file() or entry_path.is_symlink() or entry_path.stat().st_nlink != 1:
                errors.append("需要普通的界面入口 ui/" + view.stdio.entry)
        except (ValueError, OSError) as exc:
            errors.append(str(exc))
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
    symbols, _ = _sdk()
    entries = {"ui": ("register_ui",), "services": ("apply", "register_services")}
    if "service_process" in data:
        entries["services"] = ("register_services",)
    if isinstance(data.get("service_process"), dict) and "stdio" in data["service_process"]:
        entries["services"] = ()
    if uses_stdio_ui(data):
        entries["ui"] = ()
    if "system_services" in data:
        entries["services"] = ("register_system",)
    known = {"services"}
    for info in installed().values():
        known.update(info["system_services"].get("components", {}))
    for component, enabled in components.items():
        if component not in known:
            warnings.append(f"未知组件 {component}")
        if type(enabled) is not bool:
            errors.append(f"components.{component} 必须是布尔值")
    checked = 0
    # 技能、命令、主题等数据目录可包含供用户另行执行的脚本，不作为宿主入口检查。
    code = known - {"agents", "commands", "hooks", "themes", "skills", "mcp", "lsp", "team_templates"}
    for component in sorted(code):
        entrypoints = entries.get(component, ())
        folder = directory / component
        entry = folder / "__init__.py"
        if folder.is_symlink():
            errors.append(f"{component} 目录不能是符号链接")
            continue
        if (
            entrypoints
            and components.get(component) is True
            and not entry.is_file()
            and f"{component}_process" not in data
        ):
            errors.append(f"缺少 {component}/__init__.py")
        for path in sorted(folder.rglob("*.py")):
            _check_file(path, directory, entrypoints if path == entry else (), symbols, errors)
            checked += 1
    return {"ok": not errors, "name": name, "files": checked, "errors": errors, "warnings": warnings}
