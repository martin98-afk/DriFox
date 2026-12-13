"""参数错误时生成工具用法摘要，让模型不必再查一次 schema。"""

from __future__ import annotations

import json

_MAX_PROPS = 10


def _example_value(spec: dict):
    if "default" in spec:
        return spec["default"]
    if spec.get("enum"):
        return spec["enum"][0]
    kind = spec.get("type")
    if kind == "string":
        return "..."
    if kind == "integer":
        return 1
    if kind == "number":
        return 1.0
    if kind == "boolean":
        return True
    if kind == "array":
        return []
    if kind == "object":
        return {}
    return "..."


def _example_from_schema(props: dict, required: list) -> dict:
    names = [n for n in required if n in props] or list(props)[:1]
    return {n: _example_value(props[n] or {}) for n in names}


def build_usage_hint(tool_name: str, missing: list | None = None) -> str:
    """返回工具的正确用法；取不到 schema 时返回空串。"""
    try:
        from app.tools.registry import ToolRegistry

        entry = ToolRegistry.get_instance().get(tool_name)
    except Exception:
        entry = None
    if entry is None:
        return ""
    fn = entry.schema.get("function", {}) if isinstance(entry.schema, dict) else {}
    desc = (fn.get("description") or entry.description or "").strip()
    params = fn.get("parameters") or {}
    props = params.get("properties") or {}
    required = params.get("required") or []
    lines = [f"## {tool_name}", desc]
    if missing:
        lines.append(f"缺少: {', '.join(missing)}")
    if props:
        shown = [n for n in required if n in props] + [n for n in props if n not in required]
        shown = shown[:_MAX_PROPS]
        lines.append("参数:")
        for name in shown:
            spec = props[name] or {}
            mark = "必填" if name in required else "可选"
            text = (spec.get("description") or "").strip()
            lines.append(f"- {name}（{spec.get('type', 'any')}，{mark}）{text}")
        if len(props) > len(shown):
            lines.append(f"- 另有 {len(props) - len(shown)} 个可选参数，用 tool_search 查")
    example = _example_from_schema(props, required)
    if example:
        lines.append(f"示例: {json.dumps(example, ensure_ascii=False)}")
    return "\n".join(line for line in lines if line)
