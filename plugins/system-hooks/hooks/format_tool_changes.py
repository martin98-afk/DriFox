"""只列出发生变化的工具名，工具定义由模型按需查询。"""

_GROUPS = {
    "tools_added": "新增工具",
    "tools_updated": "变更工具",
    "tools_removed": "移除工具",
}


def hook(event: str, context: dict) -> str:
    diff = context.get("diff") or {}
    lines = []
    for key, label in _GROUPS.items():
        names = diff.get(key)
        if names:
            lines.append(f"{label}：" + "、".join(names))
    if not lines:
        return ""

    target = context.get("plugin_name") or context.get("server_name")
    if target:
        lines.insert(0, f"来源：{target}")
    if diff.get("tools_added") or diff.get("tools_updated"):
        lines.append("使用新增或变更的工具前，先用 tool_search 查询最新参数，再用 tool_execute 调用。")
    if diff.get("tools_removed"):
        lines.append("已移除的工具请勿再调用。")
    return "\n".join(lines)
