# -*- coding: utf-8 -*-
"""能力管理 · 从本机其他 agent 配置导入 MCP 服务器与技能。

只读本机配置文件；扫描结果只向界面暴露脱敏后的展示字段，完整数据留在
内存缓存，只有用户勾选并点「导入」后才写入（MCP 走 PluginManager，
技能写入用户技能目录）。

支持的 MCP 来源（对齐 codefox 的 agent-mcp-scan 口径，去掉需要项目上下文的项）：
- Claude Desktop：claude_desktop_config.json
- Claude Code：~/.claude.json 与 ~/.claude/settings.json（后者同名覆盖前者）
- Cursor（全局）：~/.cursor/mcp.json
- Codex：~/.codex/config.toml 的 [mcp_servers.<id>]
- OpenCode：<xdg>/opencode/opencode.json 或 ~/.opencode.json 的 mcp 段

支持的技能来源：
- Claude Code（用户）：~/.claude/skills
- Pi（用户）：~/.pi/skills
目录形态 <name>/SKILL.md 与单文件 <id>.md 都识别。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

MCP_SOURCE_LABELS = {
    "claude-desktop": "Claude Desktop",
    "claude-code": "Claude Code",
    "claude-code-settings": "Claude Code · settings.json",
    "cursor-global": "Cursor（全局）",
    "codex": "Codex",
    "opencode": "OpenCode",
}

SKILL_SOURCE_LABELS = {
    "claude-user": "Claude Code（用户）",
    "pi-user": "Pi（用户）",
}

_SAFE_NAME_RE = re.compile(r"[^\w\u4e00-\u9fff.-]+")


def _read_text(path: Path) -> Tuple[Optional[str], Optional[str]]:
    """返回 (text, error)。文件不存在 → (None, None)；其它读失败 → (None, error)。"""
    try:
        return path.read_text(encoding="utf-8"), None
    except FileNotFoundError:
        return None, None
    except (OSError, UnicodeDecodeError) as e:
        return None, f"{type(e).__name__}: {e}"


def _as_str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _string_map(value: Any) -> Dict[str, str]:
    if not isinstance(value, dict):
        return {}
    out: Dict[str, str] = {}
    for key, val in value.items():
        if not isinstance(key, str) or not key:
            continue
        if isinstance(val, str):
            out[key] = val
        elif isinstance(val, (int, float, bool)):
            out[key] = str(val)
    return out


def _string_list(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    return [str(v) for v in value if isinstance(v, (str, int, float))]


_CRED_URL_RE = re.compile(r"(://)[^/@\s]+@")


def _mask_url(url: str) -> str:
    return _CRED_URL_RE.sub(r"\1••••@", url) if url else ""


def build_mcp_candidate(
    kind: str,
    label: str,
    source_path: Path,
    raw_key: str,
    raw: Any,
) -> Optional[Dict[str, Any]]:
    """把一个来源里的原始条目归一化为候选（含脱敏展示字段与完整数据）。"""
    if not isinstance(raw, dict):
        return None
    warnings: List[str] = []
    url = _as_str(raw.get("url"))
    cmd_field = raw.get("command")
    command = ""
    args: List[str] = []
    if isinstance(cmd_field, str):
        command = cmd_field.strip()
        args = _string_list(raw.get("args"))
    elif isinstance(cmd_field, list):
        parts = [str(p) for p in cmd_field if isinstance(p, str)]
        if parts:
            command, args = parts[0], parts[1:] + _string_list(raw.get("args"))
    env_map = _string_map(raw.get("env") if "env" in raw else raw.get("environment"))
    headers = _string_map(raw.get("headers"))
    type_str = _as_str(raw.get("type")).lower()
    transport = "http" if (url or type_str in ("http", "sse", "streamable-http", "streamable_http")) else "stdio"
    if transport == "http" and not url:
        warnings.append("缺少 url")
    if transport == "stdio" and not command:
        warnings.append("缺少 command")
    disabled = raw.get("disabled") is True or raw.get("enabled") is False

    detail = _mask_url(url) if transport == "http" else " ".join([command] + args).strip()
    meta_parts: List[str] = []
    if env_map:
        meta_parts.append("env: " + ", ".join(sorted(env_map)))
    if headers:
        meta_parts.append("headers: " + ", ".join(sorted(headers)))

    name = _as_str(raw.get("name")) or raw_key
    return {
        "id": "",
        "name": name,
        "source": kind,
        "source_label": label,
        "source_path": str(source_path),
        "transport": transport,
        "detail": detail,
        "meta": "; ".join(meta_parts),
        "warnings": warnings,
        "disabled": disabled,
        "full": {
            "type": transport,
            "enabled": not disabled,
            "command": command,
            "args": args,
            "env": env_map,
            "url": url,
            "headers": headers,
        },
    }


def _mcp_source_specs(home: Path, env: Mapping[str, str], platform_name: str) -> List[Dict[str, Any]]:
    xdg = (env.get("XDG_CONFIG_HOME") or "").strip() or str(home / ".config")
    if platform_name == "darwin":
        claude_desktop = home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    elif platform_name == "win32":
        appdata = (env.get("APPDATA") or "").strip() or str(home / "AppData" / "Roaming")
        claude_desktop = Path(appdata) / "Claude" / "claude_desktop_config.json"
    else:
        claude_desktop = Path(xdg) / "Claude" / "claude_desktop_config.json"
    return [
        {"kind": "claude-desktop", "path": claude_desktop, "format": "mcpServers"},
        {"kind": "claude-code", "path": home / ".claude.json", "format": "mcpServers"},
        {"kind": "claude-code-settings", "path": home / ".claude" / "settings.json", "format": "mcpServers"},
        {"kind": "cursor-global", "path": home / ".cursor" / "mcp.json", "format": "mcpServers"},
        {"kind": "codex", "path": home / ".codex" / "config.toml", "format": "codex"},
        {
            "kind": "opencode",
            "paths": [Path(xdg) / "opencode" / "opencode.json", home / ".opencode.json"],
            "format": "opencode",
        },
    ]


def _extract_raw_entries(fmt: str, text: str) -> Tuple[Optional[List[Tuple[str, Any]]], Optional[str]]:
    """按格式取出 [(key, raw_dict), ...]；解析失败返回 error 文案。"""
    if fmt == "mcpServers":
        data, err = _parse_json(text)
        if err:
            return None, err
        if not isinstance(data, dict):
            return None, "根节点不是 JSON 对象"
        servers = data.get("mcpServers")
        if not isinstance(servers, dict):
            return [], None
        return [(str(k), v) for k, v in servers.items()], None
    if fmt == "codex":
        import tomllib

        try:
            data = tomllib.loads(text)
        except Exception as e:  # noqa: BLE001
            return None, f"TOML 解析失败: {e}"
        servers = data.get("mcp_servers")
        if not isinstance(servers, dict):
            return [], None
        return [(str(k), v) for k, v in servers.items() if isinstance(v, dict)], None
    if fmt == "opencode":
        data, err = _parse_json(text)
        if err:
            return None, err
        if not isinstance(data, dict):
            return None, "根节点不是 JSON 对象"
        container = data.get("mcp")
        if not isinstance(container, dict):
            return [], None
        out: List[Tuple[str, Any]] = []
        for key, raw in container.items():
            if not isinstance(raw, dict):
                continue
            type_str = _as_str(raw.get("type")).lower()
            if type_str == "remote" or _as_str(raw.get("url")):
                out.append(
                    (
                        str(key),
                        {
                            "name": key,
                            "type": "http",
                            "url": raw.get("url", ""),
                            "headers": raw.get("headers"),
                            "enabled": raw.get("enabled", True),
                        },
                    )
                )
            else:
                cmd = raw.get("command")
                args = raw.get("args")
                if isinstance(cmd, list):
                    args = list(cmd[1:]) + _string_list(args)
                    cmd = cmd[0] if cmd else ""
                out.append(
                    (
                        str(key),
                        {
                            "name": key,
                            "type": "stdio",
                            "command": cmd if isinstance(cmd, str) else "",
                            "args": args,
                            "env": raw.get("environment", raw.get("env")),
                            "enabled": raw.get("enabled", True),
                        },
                    )
                )
        return out, None
    return None, f"未知配置格式: {fmt}"


def _parse_json(text: str) -> Tuple[Any, Optional[str]]:
    try:
        return json.loads(text), None
    except (ValueError, TypeError) as e:
        return None, f"JSON 解析失败: {e}"


def scan_mcp_sources(
    *,
    home: Optional[Path] = None,
    env: Optional[Mapping[str, str]] = None,
    platform_name: Optional[str] = None,
    existing_names: Iterable[str] = (),
) -> Dict[str, Any]:
    """扫描本机其他 agent 的 MCP 配置。

    Returns:
        {"sources": [report...], "candidates": [脱敏候选...], "_full": {id: 完整候选}}
    """
    h = Path(home) if home is not None else Path.home()
    e = os.environ if env is None else env
    plat = platform_name or sys.platform
    existing = {str(n) for n in (existing_names or ()) if n}

    sources: List[Dict[str, Any]] = []
    candidates: List[Dict[str, Any]] = []
    full_map: Dict[str, Dict[str, Any]] = {}
    claude_code_merged: Dict[str, Dict[str, Any]] = {}
    seq = 0

    for spec in _mcp_source_specs(h, e, plat):
        kind = spec["kind"]
        label = MCP_SOURCE_LABELS.get(kind, kind)
        paths = spec.get("paths") or [spec["path"]]
        chosen = paths[0]
        text: Optional[str] = None
        read_err: Optional[str] = None
        for idx, candidate_path in enumerate(paths):
            text, read_err = _read_text(candidate_path)
            if text is not None or read_err is not None or idx == len(paths) - 1:
                chosen = candidate_path
                break
        report: Dict[str, Any] = {
            "kind": kind,
            "label": label,
            "path": str(chosen),
            "exists": text is not None,
            "count": 0,
            "error": "",
        }
        if read_err:
            report["error"] = read_err
            sources.append(report)
            continue
        if text is None:
            sources.append(report)
            continue
        entries, parse_err = _extract_raw_entries(spec["format"], text)
        if parse_err:
            report["error"] = parse_err
            sources.append(report)
            continue
        collected: List[Dict[str, Any]] = []
        for key, raw in entries or []:
            cand = build_mcp_candidate(kind, label, chosen, key, raw)
            if cand is not None:
                collected.append(cand)
        report["count"] = len(collected)
        sources.append(report)
        if kind in ("claude-code", "claude-code-settings"):
            # 两个文件合并：settings.json 同名覆盖 .claude.json（对齐 codefox）
            for cand in collected:
                claude_code_merged[cand["name"]] = cand
            continue
        for cand in collected:
            seq += 1
            cand["id"] = f"c{seq}"
            cand["exists"] = cand["name"] in existing
            full = cand.pop("full")
            full["name"] = cand["name"]
            full.update(
                {
                    "id": cand["id"],
                    "name": cand["name"],
                    "source": cand["source"],
                    "transport": cand["transport"],
                    "disabled": cand["disabled"],
                }
            )
            full_map[cand["id"]] = full
            candidates.append(cand)

    for name, cand in claude_code_merged.items():
        seq += 1
        cand["id"] = f"c{seq}"
        cand["name"] = name
        cand["exists"] = name in existing
        full = cand.pop("full")
        full.update(
            {
                "id": cand["id"],
                "name": name,
                "source": cand["source"],
                "transport": cand["transport"],
                "disabled": cand["disabled"],
            }
        )
        full_map[cand["id"]] = full
        candidates.append(cand)

    return {"sources": sources, "candidates": candidates, "_full": full_map}


# ──────────────────────── 技能 ────────────────────────


def parse_frontmatter(text: str) -> Tuple[Dict[str, str], str]:
    """极简 YAML frontmatter 读取（只需 name/description 等字符串字段）。"""
    stripped = text.lstrip("\ufeff")
    match = re.match(r"^---\r?\n([\s\S]*?)\r?\n---\r?\n?", stripped)
    if not match:
        return {}, stripped
    data: Dict[str, str] = {}
    for raw_line in match.group(1).splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            data[key] = value
    return data, stripped[match.end() :]


def _skill_roots(home: Path) -> List[Dict[str, Any]]:
    return [
        {"kind": "claude-user", "path": home / ".claude" / "skills"},
        {"kind": "pi-user", "path": home / ".pi" / "skills"},
    ]


def scan_skill_sources(
    *,
    home: Optional[Path] = None,
    existing_names: Iterable[str] = (),
) -> Dict[str, Any]:
    """扫描本机其他 agent 的技能目录。"""
    h = Path(home) if home is not None else Path.home()
    existing = {str(n) for n in (existing_names or ()) if n}
    sources: List[Dict[str, Any]] = []
    candidates: List[Dict[str, Any]] = []
    full_map: Dict[str, Dict[str, Any]] = {}
    seq = 0

    for spec in _skill_roots(h):
        kind = spec["kind"]
        label = SKILL_SOURCE_LABELS.get(kind, kind)
        root: Path = spec["path"]
        report: Dict[str, Any] = {
            "kind": kind,
            "label": label,
            "path": str(root),
            "exists": root.is_dir(),
            "count": 0,
            "error": "",
        }
        if not root.is_dir():
            sources.append(report)
            continue
        try:
            entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
        except OSError as e:
            report["error"] = f"{type(e).__name__}: {e}"
            sources.append(report)
            continue
        count = 0
        for entry in entries:
            if entry.name.startswith((".", "_")):
                continue
            shape = ""
            md_file: Optional[Path] = None
            default_name = entry.name
            if entry.is_dir():
                for md_name in ("SKILL.md", "skill.md"):
                    candidate_md = entry / md_name
                    if candidate_md.is_file():
                        md_file = candidate_md
                        break
                if md_file is None:
                    continue
                shape = "dir"
            elif entry.is_file() and entry.suffix.lower() == ".md":
                md_file = entry
                shape = "file"
                default_name = entry.stem
            else:
                continue
            try:
                text = md_file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            meta, _ = parse_frontmatter(text)
            name = (meta.get("name") or default_name).strip() or default_name
            description = (meta.get("description") or "").strip()
            seq += 1
            cid = f"s{seq}"
            shape_text = "目录 <name>/SKILL.md" if shape == "dir" else "单文件 <name>.md"
            public = {
                "id": cid,
                "name": name,
                "source": kind,
                "source_label": label,
                "shape": shape_text,
                "detail": description,
                "meta": "",
                "exists": name in existing,
                "warnings": [],
            }
            candidates.append(public)
            full_map[cid] = {
                "id": cid,
                "name": name,
                "source": kind,
                "source_label": label,
                "shape": shape,
                "path": str(entry),
                "skill_md": str(md_file),
                "description": description,
            }
            count += 1
        report["count"] = count
        sources.append(report)

    return {"sources": sources, "candidates": candidates, "_full": full_map}


# ──────────────────────── 导入执行 ────────────────────────


def import_mcp_candidates(
    full_candidates: Mapping[str, Dict[str, Any]],
    selected_ids: Iterable[str],
    plugin_manager: Any,
) -> Dict[str, Any]:
    """把用户勾选的 MCP 候选写入 DriFox（经 PluginManager 的 user-custom 配置）。"""
    existing: set = set()
    try:
        if plugin_manager is not None and plugin_manager.is_initialized():
            existing = {str(s.get("name", "")) for s in (plugin_manager.get_mcp_servers() or []) if s.get("name")}
    except Exception:  # noqa: BLE001 - 读取失败按空集合处理，导入侧仍会查重
        existing = set()

    imported = skipped = failed = 0
    items: List[Dict[str, Any]] = []
    for cid in selected_ids or ():
        cand = full_candidates.get(cid)
        if not cand:
            continue
        name = str(cand.get("name") or "")
        if not name:
            failed += 1
            items.append({"name": "", "status": "failed", "error": "缺少服务器名"})
            continue
        if name in existing:
            skipped += 1
            items.append({"name": name, "status": "skipped", "error": "已存在"})
            continue
        data = {
            "type": cand.get("transport", "stdio"),
            "enabled": bool(cand.get("enabled", True)),
            "command": cand.get("command", ""),
            "args": list(cand.get("args") or []),
            "env": dict(cand.get("env") or {}),
            "url": cand.get("url", ""),
            "headers": dict(cand.get("headers") or {}),
        }
        try:
            plugin_manager.add_mcp_server(name, data)
            existing.add(name)
            imported += 1
            items.append({"name": name, "status": "imported", "error": ""})
        except Exception as e:  # noqa: BLE001
            failed += 1
            items.append({"name": name, "status": "failed", "error": str(e)})
    return {"imported": imported, "skipped": skipped, "failed": failed, "items": items}


def _safe_dir_name(name: str) -> str:
    cleaned = _SAFE_NAME_RE.sub("-", str(name or "")).strip(".- ")
    return (cleaned or "skill")[:64]


def skill_dir_name(name: str) -> str:
    """候选技能名 → 用户技能目录名（供测试与展示复用）。"""
    return _safe_dir_name(name)


def import_skill_candidates(
    full_candidates: Mapping[str, Dict[str, Any]],
    selected_ids: Iterable[str],
    mode: str = "copy",
    *,
    skills_root: Optional[Path] = None,
) -> Dict[str, Any]:
    """把勾选的技能导入用户技能目录（copy 复制 / link 符号链接）。"""
    if skills_root is None:
        from drifox_zero.sdk import get_app_data_dir

        root = Path(get_app_data_dir()) / "skills"
    else:
        root = Path(skills_root)
    root.mkdir(parents=True, exist_ok=True)
    mode = "link" if str(mode).lower() == "link" else "copy"

    imported = skipped = failed = 0
    items: List[Dict[str, Any]] = []
    for cid in selected_ids or ():
        cand = full_candidates.get(cid)
        if not cand:
            continue
        name = str(cand.get("name") or "")
        target = root / _safe_dir_name(name)
        if target.exists() or target.is_symlink():
            skipped += 1
            items.append({"name": name, "status": "skipped", "error": "已存在同名技能目录"})
            continue
        try:
            if cand.get("shape") == "dir":
                src = Path(cand["path"])
                if mode == "link":
                    os.symlink(str(src), str(target), target_is_directory=True)
                else:
                    shutil.copytree(src, target)
            else:
                src = Path(cand.get("skill_md") or cand["path"])
                target.mkdir(parents=True, exist_ok=False)
                dest = target / "SKILL.md"
                if mode == "link":
                    os.symlink(str(src), str(dest))
                else:
                    shutil.copy2(src, dest)
            imported += 1
            items.append({"name": name, "status": "imported", "error": ""})
        except Exception as e:  # noqa: BLE001
            failed += 1
            items.append({"name": name, "status": "failed", "error": str(e)})
            if target.exists() or target.is_symlink():
                try:
                    if target.is_symlink() or target.is_file():
                        target.unlink()
                    else:
                        shutil.rmtree(target, ignore_errors=True)
                except OSError:
                    pass
    return {"imported": imported, "skipped": skipped, "failed": failed, "items": items}
