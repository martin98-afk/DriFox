# -*- coding: utf-8 -*-
"""
PluginChanged Hook 函数 — 工具增删改后注入变更，小批量附完整 schema，大批量按需查询

context 由 PluginChanged 触发链注入（backend.emit_plugin_changed /
plugin_manager / mcp_tools），含：
    - action: installed/updated/uninstalled/enabled/disabled/...
    - sub_actions: tools_added/tools_removed/tools_updated/...
    - diff: {"tools_added": [], "tools_removed": [], "tools_updated": [],
             "mcp_added": [], "mcp_removed": []}

注入语义（打消模型对可用性的怀疑）：
- 新增/变更工具：注入与注册表一致的完整 schema，并声明「工具定义在会话内冻结，
  请用 tool_execute 中转调用」——tools 数组为保护 prompt cache 在会话内不变，
  插件启停不会刷新本次请求的工具定义，故新工具一律走中转。
- 移除工具：明确声明「已从工具列表移除，请勿再调用」。
- 无工具/MCP 层变化 → 空输出（不注入，避免噪音）。
"""

import json
from app.plugins.sdk import tool_registry_api

_ACTION_NAMES = {
    "installed": "插件已安装",
    "updated": "插件已更新",
    "uninstalled": "插件已卸载",
    "enabled": "插件已启用",
    "disabled": "插件已禁用",
}

# 新增/变更工具的可用性声明。tools 定义在会话内冻结（保护 prompt cache），
# 插件热装/启停不会改变本次请求的 tools 数组，因此新工具必须经 tool_execute 中转。
_AVAILABLE_NOTE = (
    "已注册（工具定义在会话内冻结以保护缓存，不随插件变更刷新）；"
    "请按下方 schema 用 tool_execute 中转调用，参数以这里提供的最新定义为准"
)
_REMOVED_NOTE = "已从工具列表移除，后续调用会返回未知工具，请勿再调用（如需同类能力请说明缺口，不要重试）"


def _tool_api(kind: str = "read"):
    """工具注册表只读面 / 注入面（实现见 sdk.tool_registry_api）。"""
    return tool_registry_api(kind, module_globals=globals())

def _get_full_schema(name: str) -> dict:
    """取单个工具的完整 tool calling schema（与 API 请求同构）

    从 ToolRegistry 现查（触发时工具已注册完成）。
    查不到（MCP 工具 mcp__ 前缀不在 registry / 已被覆盖移除）返回 {}。
    """
    try:
        api = _tool_api("read")
        reg = api["get"](name) if api else None
        if reg is None:
            return {}
        return reg.schema or {}
    except Exception:
        return {}


def hook(event: str, context: dict) -> str:
    """格式化工具/MCP 变更注入（完整 schema + 可用性声明）

    Args:
        event: 事件名称（PluginChanged）
        context: 触发上下文（见模块 docstring）

    Returns:
        变更说明；无工具/MCP 层变化时返回空串（不注入）
    """
    diff = context.get("diff") or {}
    tools_added = diff.get("tools_added") or []
    tools_removed = diff.get("tools_removed") or []
    tools_updated = diff.get("tools_updated") or []
    mcp_added = diff.get("mcp_added") or []
    mcp_removed = diff.get("mcp_removed") or []

    # 无工具/MCP 层变化（如仅 ui/theme 组件重载）→ 空输出静默
    if not (tools_added or tools_removed or tools_updated or mcp_added or mcp_removed):
        return ""

    action = context.get("action", "")
    action_name = _ACTION_NAMES.get(action, action or "插件变更")
    target = context.get("plugin_name") or context.get("server_name") or ""
    lines = [f"{action_name}{'：' + target if target else ''}"]

    def digest():
        summary = [lines[0][:180]]
        for label, names in (("新增", tools_added), ("变更", tools_updated), ("移除", tools_removed),
                             ("新增 MCP", mcp_added), ("移除 MCP", mcp_removed)):
            if names:
                summary.append(f"{label} {len(names)} 项，" + "、".join(names[:5])[:160])
        summary.append("快照保持不变。用 tool_search 查询最新定义，再用 tool_execute 调用，已移除的请勿调用。")
        return "\n".join(summary)

    if sum(map(len, (tools_added, tools_updated, tools_removed, mcp_added, mcp_removed))) > 5:
        return digest()

    if tools_added:
        lines.append(f"🟢 新增工具（{_AVAILABLE_NOTE}）：")
        for name in tools_added:
            schema = _get_full_schema(name)
            if schema:
                lines.append(f"  - {name} 完整 schema：")
                lines.append("    " + json.dumps(schema, ensure_ascii=False, separators=(",", ":")))
            else:
                # MCP 工具：registry 查不到（schema 由 MCP 动态发现），列名 + 中转方式
                lines.append(
                    f"  - {name}（MCP 工具，随 MCP 会话动态提供；不在本次 tools 列表内，"
                    f"用 tool_execute(tool_name=\"{name}\", arguments={{...}}) 调用）"
                )
    if tools_updated:
        lines.append(f"🟡 变更工具（{_AVAILABLE_NOTE}，以下为最新 schema）：")
        for name in tools_updated:
            schema = _get_full_schema(name)
            if schema:
                lines.append(f"  - {name} 最新 schema：")
                lines.append("    " + json.dumps(schema, ensure_ascii=False, separators=(",", ":")))
            else:
                lines.append(f"  - {name}（schema 经 MCP 动态提供）")
    if tools_removed:
        lines.append(f"🔴 移除工具（{_REMOVED_NOTE}：{', '.join(tools_removed)}）")
    if mcp_added:
        lines.append(
            "🟢 新增 MCP 服务器（其工具经 tool_execute 中转调用，不进本次 tools 列表）："
            + ", ".join(mcp_added)
        )
    if mcp_removed:
        lines.append("🔴 移除 MCP 服务器（其 mcp__ 前缀工具一并失效，请勿再调用）：" + ", ".join(mcp_removed))

    text = "\n".join(lines)
    return text if len(text) <= 2000 else digest()
