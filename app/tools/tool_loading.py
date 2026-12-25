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


def fit_tool_budget(tools: list[dict], config: dict, pins: set[str] | None) -> list[dict]:
    """只从冻结的按需快照延后加载。显式固定项和搜索入口优先，保持定义和相对次序。"""
    if pins is None or not config or not can_defer(s["function"]["name"] for s in tools):
        return tools
    from app.core.context.budget import resolve_context_budget
    from app.core.infra.token_estimator import count_tools_tokens

    model = str(config.get("模型名称") or config.get("model") or "gpt-4")
    budget = resolve_context_budget(config) // 4
    if count_tools_tokens(tools, model) <= budget:
        return tools
    keep = _DISCOVERY | pins
    by_name = {s["function"]["name"]: s for s in tools}
    required = [s for name, s in by_name.items() if name in keep]
    # 给延后加载的提示留空间。若必要项已超预算，交由请求层做最终检查。
    remaining = budget - count_tools_tokens(required, model) - 100
    priority = ("manage_capabilities", "skill", "mcp_manage", "read", "question", "bash")
    for name in dict.fromkeys((*priority, *by_name)):
        if name in keep or name not in by_name:
            continue
        cost = count_tools_tokens([by_name[name]], model)
        if cost <= remaining:
            keep.add(name)
            remaining -= cost
    deferred = [name for name in by_name if name not in keep]
    if not deferred:
        return tools
    hint = "窗口较小，以下工具也请按需搜索：" + "、".join(deferred)[:240]
    selected = []
    for name, schema in by_name.items():
        if name not in keep:
            continue
        if name == "tool_search":
            fn = schema["function"]
            schema = {**schema, "function": {**fn, "description": (fn.get("description") or "") + "\n" + hint}}
        selected.append(schema)
    return selected


def conversation_tools(schemas: list[dict], *, settings=None) -> list[dict]:
    """快照建立时只读取服务名，不建连、不启动 MCP SDK。"""
    from app.utils.config import Settings

    cfg = settings if settings is not None else Settings.get_instance()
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
