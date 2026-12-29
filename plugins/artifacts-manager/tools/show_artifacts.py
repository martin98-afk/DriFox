# -*- coding: utf-8 -*-
"""artifacts-manager — 成果展示工具（show_artifacts）

把已存在的文件放入当前助手消息卡片的成果栏。只做路径校验与条目拼装，
UI 与落库全走宿主通用链路：``ToolResult.artifacts`` → chat_worker 落库 tool
消息 → 宿主投递到本插件的成果栏面板 → 重开会话由 history_loader 重建。

每个成果可带一句 ``description``（这个文件是干什么的、用户拿它能做什么），
显示在成果栏条目上。不读文件内容、不复制、不移动、不生成文件。
"""

import os
from pathlib import Path
from typing import Any, Dict, Optional

from drifox_zero.sdk import IMAGE_EXTENSIONS, ToolResult

GROUP_READ = "文件读取"
MAX_PATHS = 8

_SCHEMA = {
    "type": "function",
    "function": {
        "name": "show_artifacts",
        "description": (
            "把本轮成品放入成果栏，供预览、打开或拖拽导出。视频有播放入口，图片、视频返回可在正文引用的 Markdown。"
            "每项必须写 description：文件干什么、用户拿它能做什么。"
            "相对路径按会话工作目录解析，工作目录外必须给绝对路径。不读内容、不生成、不复制、不移动。一次最多 8 个。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "maxItems": 8,
                    "description": "成果列表（1~8 项），每项包含 path 与 description",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string", "description": "文件路径"},
                            "description": {
                                "type": "string",
                                "description": "这个成果是干什么的（一句话，会显示在成果栏条目上）",
                            },
                        },
                        "required": ["path", "description"],
                    },
                },
            },
            "required": ["items"],
        },
    },
}


def _resolve(workdir: Optional[Path], path: str) -> Path:
    """绝对路径直用；环境变量/~ 展开；相对路径基于会话工作目录"""
    p = Path(os.path.expandvars(path)).expanduser()
    if p.is_absolute():
        return p
    return (workdir or Path.cwd()) / p


def _parse_entries(kwargs):
    """解析 items（新契约）或旧版 paths；返回 [(path, description)]"""
    raw = kwargs.get("items")
    if raw is None:
        raw = kwargs.get("paths")
    if isinstance(raw, (str, dict)):
        raw = [raw]
    if not isinstance(raw, list):
        return None
    entries = []
    for entry in raw:
        if isinstance(entry, dict):
            path = str(entry.get("path") or "").strip()
            desc = str(entry.get("description") or entry.get("caption") or "").strip()
        else:
            path = str(entry or "").strip()
            desc = ""
        if not path:
            continue
        entries.append((path, desc))
    return entries


def _preview(args: dict) -> str:
    """折叠头只列成果说明，完整路径仍可在参数区查看。"""
    entries = _parse_entries(args) or []
    labels = [desc or Path(path).name for path, desc in entries[:2]]
    result = " · ".join(" ".join(label.split())[:40] for label in labels)
    return f"{result} 等 {len(entries)} 项" if len(entries) > 2 else result


def _reference(path: Path) -> str:
    """已核实的媒体给出正文写法，原生路径仍由成果栏持有。"""
    ext = path.suffix.lower()
    if ext in IMAGE_EXTENSIONS or ext == ".svg":
        label = "![预览]"
    elif ext in {".mp4", ".m4v", ".mov", ".webm", ".mkv", ".avi", ".ogv"}:
        label = "[播放视频]"
    else:
        return str(path)
    target = path.as_posix()
    if any(c in target for c in '<>[]\r\n\t"`\\'):
        target = path.as_uri()
    elif any(c in target for c in " ()"):
        target = f"<{target}>"
    return f"{label}({target})"


def _show_impl(tool_ctx, **kwargs):
    workdir = Path(tool_ctx["workdir"]) if tool_ctx.get("workdir") else None
    entries = _parse_entries(kwargs)
    if entries is None:
        return ToolResult(False, error="items 必须是成果列表")
    if not entries:
        return ToolResult(False, error="items 为空：至少给一个文件路径")
    truncated = len(entries) > MAX_PATHS
    entries = entries[:MAX_PATHS]

    items = []
    skipped = []
    for p, desc in entries:
        try:
            full = _resolve(workdir, p).absolute()
        except OSError, RuntimeError, ValueError:
            skipped.append(p)
            continue
        if not full.is_file():
            skipped.append(p)
            continue
        try:
            size = full.stat().st_size
        except OSError:
            size = None
        item: Dict[str, Any] = {"path": str(full)}
        if desc:
            item["description"] = desc
        if size:
            item["size"] = size
        items.append(item)

    if not items:
        return ToolResult(False, error=f"没有可展示的文件（不存在或不是普通文件）：{', '.join(skipped)}")

    lines = [f"已放入成果栏（{len(items)} 项）："]
    for it in items:
        desc = it.get("description")
        lines.append(f"- {_reference(Path(it['path']))}" + (f" — {desc}" if desc else ""))
    if skipped:
        lines.append(f"跳过 {len(skipped)} 项（不存在或不是文件）：{', '.join(skipped)}")
    if truncated:
        lines.append(f"超出上限，仅展示前 {MAX_PATHS} 项")
    return ToolResult(True, content="\n".join(lines), artifacts=items)


def register(registry):
    registry.register(
        "show_artifacts",
        _SCHEMA,
        impl=_show_impl,
        preview=_preview,
        danger="safe",
        icon="folder",
        cn_name="展示成果",
        group=GROUP_READ,
        description="把文件放入成果栏",
        aliases=["present_files", "show_files"],
        metadata={"discovery_intent": "artifacts", "permission_arg": "items"},
    )
