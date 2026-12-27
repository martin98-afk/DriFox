"""只读开发工具。读取分发声明与待检查的源码，不导入受检插件。"""

from __future__ import annotations

import ast
import json
from difflib import get_close_matches
from pathlib import Path

from drifox_zero.capabilities import catalog
from drifox_zero.contracts.manifest_schema import validate_manifest
from drifox_zero.distribution import installed, root
from drifox_zero.loaders._source_file import read_manifest_bytes, read_source
from drifox_zero.plugin_deps import PLUGIN_NAME_RE
from drifox_zero.version_gate import check_api_version, check_host_version


def read_manifest(directory: Path) -> dict:
    raw = read_manifest_bytes(directory / ".drifox-plugin/plugin.json")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("plugin.json 顶层必须是对象")
    return data


def _manifests(directory: Path, *, follow_links=True):
    for path in sorted(directory.glob("*/.drifox-plugin/plugin.json")):
        if not follow_links and path.parent.parent.is_symlink():
            continue
        try:
            manifest = read_manifest(path.parent.parent)
        except OSError, ValueError, RecursionError:
            continue
        name = manifest.get("name")
        if isinstance(name, str) and PLUGIN_NAME_RE.fullmatch(name):
            yield name, manifest


def _service_entry(owner, cid, contract, caps, source):
    if not isinstance(contract, dict) or not isinstance(caps, list) or cid not in caps:
        return None
    if catalog.service_owner(cid) != owner:
        return None
    sides = contract.get("surfaces", [])
    if not isinstance(sides, list) or not all(isinstance(side, str) and side.isidentifier() for side in sides):
        return None
    # 只展示契约字段，不把插件自定义配置或终端控制符带入诊断。
    fields = {}
    for key in ("summary", "signature", "returns", "example", "version"):
        value = contract.get(key, "")
        if key == "version" and type(value) is int:
            fields[key] = value
        elif not isinstance(value, str) or not value.isprintable():
            return None
        elif value:
            fields[key] = value
    return {
        "id": cid,
        "owner": owner,
        "source": source,
        "kind": "service",
        "modes": [],
        "style": "factory",
        "level": "high",
        "surfaces": sides,
        "summary": fields.pop("summary", ""),
        "contract": fields,
    }


def capability_index(user_root: Path | None = None) -> dict[str, dict]:
    """按需列出用户服务契约，但不覆盖随包声明，不改变运行时能力表。"""
    index = {}
    for owner, manifest in installed().items():
        exports = manifest["system_services"]
        for cid, spec in exports.get("provides", {}).items():
            index[cid] = {
                "id": cid,
                "owner": owner,
                "kind": "capability",
                "source": "system",
                "modes": exports.get("modes", ["*"]),
                "style": spec.get("style", "factory"),
                "level": spec["level"],
                "surfaces": spec["surfaces"],
                "summary": spec["summary"],
                "contract": spec.get("contract", {}),
            }
    for source, directory in (("system", root() / "plugins"), ("user", user_root)):
        if directory is None:
            continue
        for owner, manifest in _manifests(directory, follow_links=source == "user"):
            contracts = manifest.get("service_contracts")
            if not isinstance(contracts, dict):
                continue
            for cid, contract in contracts.items():
                entry = _service_entry(owner, cid, contract, manifest.get("capabilities"), source)
                if entry is not None:
                    index.setdefault(cid, entry)
    return dict(sorted(index.items()))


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
    if "service_process" in data:
        from types import SimpleNamespace
        from drifox_zero.loaders.process_service import Supervisor

        if {c for c, enabled in components.items() if enabled} != {"services"}:
            errors.append("独立服务只能声明 services 组件")
        if "ui_process" in data or "ui_worker" in data:
            errors.append("独立服务不能混用 UI 进程模式")
        try:
            supervisor = Supervisor(SimpleNamespace(name=name, path=directory, manifest=data))
            if missing := sorted(set(supervisor.ids) - set(caps)):
                errors.append("独立服务缺少授权 " + ", ".join(missing))
        except (ValueError, PermissionError) as exc:
            errors.append(str(exc))
    symbols, _ = _sdk()
    entries = {"ui": ("register_ui",), "services": ("apply", "register_services")}
    if "service_process" in data:
        entries["services"] = ("register_services",)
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
