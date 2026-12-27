"""参数错误时只提供纠错需要的约束，不用猜测的占位值代替实际参数。"""

import json
from itertools import islice


def _field(spec):
    if not isinstance(spec, dict):
        return "any"
    parts = [str(spec.get("type", "any"))[:48]]
    choices = spec.get("enum")
    if (
        isinstance(choices, list)
        and 0 < len(choices) <= 8
        and all(isinstance(value, (str, bool, int, float)) and len(str(value)) <= 32 for value in choices)
    ):
        parts.append(json.dumps(choices, ensure_ascii=False, separators=(",", ":")))
    for key in ("minimum", "maximum", "minItems", "maxItems", "minLength", "maxLength"):
        if isinstance(spec.get(key), (int, float)):
            parts.append(f"{key}={spec[key]}")
    inner = spec.get("items") if spec.get("type") == "array" else spec
    if isinstance(inner, dict) and isinstance(inner.get("required"), list) and inner["required"]:
        keys = inner["required"]
        parts.append("内部必填 " + ",".join(str(k)[:48] for k in keys[:6]) + ("…" if len(keys) > 6 else ""))
    desc = spec.get("description")
    if isinstance(desc, str) and desc:
        parts.append(desc[:100] + ("…" if len(desc) > 100 else ""))
    return " ".join(parts)


def build_usage_hint(tool_name: str, missing: list | None = None) -> str:
    """缺参时仅列出待修正项，解析失败时给出必填项或可选入口。"""
    from .registry import ToolRegistry

    entry = ToolRegistry.get_instance().get(tool_name)
    if entry is None or not isinstance(entry.schema, dict):
        return ""
    fn = entry.schema.get("function")
    params = fn.get("parameters") if isinstance(fn, dict) else None
    if not isinstance(params, dict):
        return ""
    props = params.get("properties")
    props = props if isinstance(props, dict) else {}
    required = params.get("required")
    required = required if isinstance(required, list) else []
    fields = missing or required or props
    if not fields:
        return ""
    title = "保留其他参数，补齐必填项" if missing else ("必填项" if required else "可选参数")
    lines = [title]
    for name in islice(fields, 10):
        if not isinstance(name, str):
            continue
        line = f"- {name} {_field(props.get(name))}"
        if len(line) + sum(map(len, lines)) > 720:
            break
        lines.append(line)
    if len(lines) - 1 < len(fields):
        lines.append("其余字段请核对完整工具定义。")
    return "\n".join(lines)
