"""主对话工具定义的加载策略。只缩减已获准的快照，执行仍由宿主审批。"""

from collections.abc import Iterable

_DISCOVERY = {"tool_search", "tool_execute"}
_DIRECT = _DISCOVERY | {
    "programmatic",
    "read",
    "grep",
    "glob",
    "list",
    "write",
    "edit",
    "multi_edit",
    "bash",
    "question",
    "skill",
    "mcp_manage",
    "manage_capabilities",
    "subagent",
    "subagent_thread",
    "todowrite",
    "todoread",
    "websearch",
    "webfetch",
    "team_manage",
    "team_task",
    "team_send_message",
}


def pinned_names(settings) -> set[str]:
    names = settings.pinned_tools.value
    return {n for n in names if isinstance(n, str)} if isinstance(names, list) else set()


def can_defer(names: Iterable[str]) -> bool:
    return _DISCOVERY.issubset(names)


def project_tools(schemas: list[dict], settings, *, servers: Iterable[str] = ()) -> list[dict]:
    """保留常用和固定工具，在搜索说明里提供短目录。缺少任一中转工具时保留原列表。"""
    if not getattr(getattr(settings, "ai_capability_management", None), "value", False):
        schemas = [s for s in schemas if s["function"]["name"] != "manage_capabilities"]
    names = [s["function"]["name"] for s in schemas]
    discoverable = can_defer(names)
    direct = _DIRECT | pinned_names(settings) if discoverable and settings.tool_loading.value == "auto" else set(names)
    kept, catalog, connected = [], [], set()
    for name, schema in zip(names, schemas):
        if name in direct:
            kept.append(schema)
        elif name.startswith("mcp__"):
            connected.add(name.split("__", 2)[1])
        else:
            brief = (schema["function"].get("description") or "").strip().partition("\n")[0][:24].strip()
            catalog.append(f"{name}（{brief}）" if brief else name)

    def describe(label, items, budget=240):
        entries = sorted(items)
        shown = []
        for entry in entries[:40]:
            if len(entry) > budget:
                break
            shown.append(entry)
            budget -= len(entry) + 1
        tail = "…用 tool_search(mode=\"list\") 查看更多" if len(shown) < len(entries) else ""
        return label + "、".join(shown) + tail

    hints = []
    if catalog:
        hints.append(describe("按需工具（先搜索再用 tool_execute 调用）：", catalog, 480))
    if connected:
        hints.append(describe("已连接的 MCP（按服务名和动作搜索）：", connected))
    if servers and discoverable and "mcp_manage" in names:
        hints.append(describe("按需 MCP（用 mcp_manage 的 enable 连接，用完 disable）：", servers))
    if not hints:
        return kept
    for index, item in enumerate(kept):
        fn = item["function"]
        if fn["name"] == "tool_search":
            desc = "\n".join([fn.get("description") or "", *hints])
            kept[index] = {**item, "function": {**fn, "description": desc}}
            break
    return kept


def conversation_tools(schemas: list[dict]) -> list[dict]:
    """快照建立时只读取服务名，不建连、不启动 MCP SDK。"""
    from app.utils.config import Settings

    cfg = Settings.get_instance()
    names = {s["function"]["name"] for s in schemas}
    servers = []
    if cfg.mcp_enabled.value and "mcp_manage" in names and can_defer(names):
        from app.plugins.managers.plugin_manager import PluginManager

        manager = PluginManager.get_instance()
        if manager.is_initialized():
            servers = [
                s["name"] for s in manager.get_mcp_servers() if not s.get("enabled", True) and s.get("onDemand") is True
            ]
    return project_tools(schemas, cfg, servers=servers)
