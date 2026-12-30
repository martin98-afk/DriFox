"""只读开发工具。读取分发声明与待检查的源码，不导入受检插件。"""

from __future__ import annotations

import ast
import json
from pathlib import Path

from drifox_zero.capabilities import catalog
from drifox_zero.capabilities.metadata import (
    _manifests,
    read_manifest,
)
from drifox_zero.capabilities.metadata import (
    capability_index as capability_index,
)
from drifox_zero.dev import validation
from drifox_zero.dev.validation import suggest as suggest
from drifox_zero.distribution import installed, root
from drifox_zero.loaders._source_file import read_source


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


def _sdk():
    symbols = {"LiveObject", "sdk_stability", "use"}
    stable = set()
    for data in installed().values():
        exports = data["system_services"]
        symbols.update(exports.get("sdk", {}))
        stable.update(exports.get("stable", ()))
    return symbols, stable


def generate_types(index: dict, language: str) -> str:
    return validation.generate_types(index, language, stable=_sdk()[1])


def _check_imports(tree, relative, errors):
    symbols, _ = _sdk()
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
        entries = [(item.get("name"), item) if isinstance(item, dict) else (None, item) for item in servers["Servers"]]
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


def host_checker():
    index = capability_index()
    return lambda directory: check_plugin(directory, index)


def check_plugin(directory: Path, index: dict) -> dict:
    from drifox_zero.loaders.stdio_ui import ViewSpec, uses_stdio_ui

    data = read_manifest(directory)
    known = set()
    for info in installed().values():
        known.update(info["system_services"].get("components", {}))
    # 数据目录可包含供用户另行执行的脚本，不作为宿主入口检查。
    assets = {"agents", "commands", "hooks", "themes", "skills", "mcp", "lsp", "team_templates"}
    entries: dict[str, tuple[str, ...] | None] = {name: None if name in assets else () for name in known - {"services"}}
    entries["ui"] = () if uses_stdio_ui(data) else ("register_ui",)
    result = validation.check_plugin(
        directory,
        index,
        components_policy=entries,
        check_imports=_check_imports,
        allow_system=directory.parent == root() / "plugins",
    )
    errors = result["errors"]
    components = data.get("components")
    if not isinstance(components, dict):
        components = {}
    caps = data.get("capabilities", [])
    _check_mcp(directory, components.get("mcp") is True, errors)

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
    result["ok"] = not errors
    return result
