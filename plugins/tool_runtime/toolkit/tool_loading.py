"""主对话工具定义的加载策略。只缩减已获准的快照，执行仍由宿主审批。"""

from collections.abc import Iterable

from .capability_overview import DISCOVERY_RULE, OVERVIEW_PREFIX, overview, overview_variants

_DISCOVERY = {"tool_search", "tool_execute"}
# 新会话常用入口。其余工具仍可按用途发现，显式固定和助手档位优先。
_DIRECT = _DISCOVERY | {
    "read",
    "grep",
    "glob",
    "write",
    "edit",
    "bash",
    "show_artifacts",
    "capture_preview",
    "programmatic",
    "question",
    "skill",
    "mcp_manage",
    "manage_capabilities",
    "websearch",
}
_TEAM = {"team_manage", "team_task", "team_send_message", "team_review_permission"}


def pinned_names(settings) -> set[str]:
    names = settings.pinned_tools.value
    return {n for n in names if isinstance(n, str)} if isinstance(names, list) else set()


def can_defer(names: Iterable[str]) -> bool:
    if isinstance(names, list):
        return all(name in names for name in _DISCOVERY)
    return _DISCOVERY.issubset(names)


def can_discover(name: str, session_id: str, denied, *, child=False) -> bool:
    """按实际工具复核可见性。只去掉按需加载的裁剪，保留角色、只读等限制。"""
    from .registry import ToolRegistry

    if name.lower() in denied or (name.startswith("mcp__") and "mcp" in denied):
        return False
    if name == "send_parent" and not child:
        return False
    registry = ToolRegistry.get_instance()
    entry = registry.get(name)
    if entry is None and not name.startswith("mcp__"):
        return False
    schema = entry.schema if entry else {"type": "function", "function": {"name": name}}
    visible = registry.apply_schema_filters([schema], {"session_id": session_id, "nested_call": True})
    return any(s.get("function", {}).get("name") == name for s in visible)


def discovery_rule(snapshot: dict) -> str:
    """与工具快照共用模式和权限判断，绝不重新读取运行中变化的设置。"""
    if snapshot.get("pins") is None or not can_defer(s["function"]["name"] for s in snapshot["tools"]):
        return ""
    return DISCOVERY_RULE


def project_tools(
    schemas: list[dict], settings, *, servers: Iterable[str] = (), direct_names=None, summarize=False
) -> list[dict]:
    """保留常用和固定工具，在搜索说明里提供短目录。缺少任一中转工具时保留原列表。"""
    if not getattr(getattr(settings, "ai_capability_management", None), "value", False):
        schemas = [s for s in schemas if s["function"]["name"] != "manage_capabilities"]
    names = [s["function"]["name"] for s in schemas]
    if not can_defer(names):
        return list(schemas)
    if direct_names is not None:
        direct = direct_names
    elif settings.tool_loading.value == "auto":
        direct = _DIRECT | pinned_names(settings)
        # team_task 仅对已入队会话可见；保留整组已授权协作入口。
        if "team_task" in names:
            direct |= _TEAM
    elif not servers or (not summarize and "mcp_manage" not in names):
        # 全量模式没有延后项，也没有待连接服务提示，无需再逐项分类。
        return list(schemas)
    else:
        direct = set(names)
    kept, catalog, connected = [], [], set()
    local = []
    for name, schema in zip(names, schemas):
        if name in direct:
            kept.append(schema)
        elif name.startswith("mcp__"):
            connected.add(name.split("__", 2)[1])
        elif summarize:
            local.append(schema["function"])
        else:
            description = schema["function"].get("description") or ""
            # 只取首行的前 24 字，避免 partition 复制整段多行插件说明。
            brief = description.lstrip()[:24].partition("\n")[0].strip()
            catalog.append(f"{name}（{brief}）" if brief else name)

    def describe(label, items, budget=240):
        entries = sorted(items)
        shown = []
        for entry in entries[:40]:
            if len(entry) > budget:
                break
            shown.append(entry)
            budget -= len(entry) + 1
        tail = '…用 tool_search(mode="list") 查看更多' if len(shown) < len(entries) else ""
        return label + "、".join(shown) + tail

    hints = []
    if summarize and (local or connected or servers):
        if line := overview(local, connected, servers):
            hints.append(line)
    if catalog:
        hints.append(describe("按需工具（先搜索再用 tool_execute 调用）：", catalog, 480))
    if connected and not summarize:
        hints.append(describe("已连接的 MCP（按服务名和动作搜索）：", connected))
    if servers and not summarize and "mcp_manage" in names:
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


def fit_tool_budget(
    tools: list[dict], config: dict, pins: set[str] | None, *, snapshot_cache: dict | None = None
) -> list[dict]:
    """只从冻结的按需快照延后加载。显式固定项和搜索入口优先，保持定义和相对次序。"""
    if pins is None or not config or not can_defer(s["function"]["name"] for s in tools):
        return tools
    from ..dependencies import budget as _budget_service

    model = str(config.get("模型名称") or config.get("model") or "gpt-4")
    budget = _budget_service.resolve_context_budget(config) // 4
    if snapshot_cache is None:
        return _fit_tools(tools, pins, model, budget)

    # 仅冻结快照可复用。每份快照只留一种投影，解析器的有效窗口仍逐次重算。
    key = model, budget, frozenset(pins)
    previous = snapshot_cache.get("projection")
    if previous and previous[0] is tools and previous[1] == key:
        return previous[2]
    selected = _fit_tools(tools, pins, model, budget)
    snapshot_cache["projection"] = tools, key, selected
    return selected


def _fit_tools(tools: list[dict], pins: set[str], model: str, budget: int) -> list[dict]:
    from ..dependencies import base_tokens

    if base_tokens.count_tools_tokens(tools, model) <= budget:
        return tools
    # read 是已授权会话的基础入口，预算收缩时仍直接提供定义。只筛选现有快照，不补回禁用工具。
    keep = _DISCOVERY | pins | {"read"}
    by_name = {s["function"]["name"]: s for s in tools}
    # 小窗口先卸下可重建的目录预览，保留参数契约、固定项和实际调用指引。
    search = by_name["tool_search"]
    fn = search["function"]
    description = fn.get("description") or ""
    original_lines = description.splitlines()
    lines = [
        line
        for line in original_lines
        if not line.startswith(
            (
                OVERVIEW_PREFIX,
                "按需工具（",
                "可搜索的工具：",
                "当前工具快照的 MCP 服务：",
                "已连接的 MCP（",
                "按需 MCP（",
            )
        )
    ]
    if len(lines) < len(original_lines):
        by_name["tool_search"] = {**search, "function": {**fn, "description": "\n".join(lines)}}
    preview = next((s for s in original_lines if s.startswith(OVERVIEW_PREFIX)), "")
    variants = overview_variants(preview)
    base = by_name["tool_search"]

    def with_preview(items, extra):
        fn = base["function"]
        desc = (fn.get("description") or "") + "\n" + extra
        updated = {**base, "function": {**fn, "description": desc}}
        return [updated if s is base else s for s in items]

    # 只有概览过大时先降级展示，不因此挤掉本来放得下的直调工具。
    if len(variants) > 1:
        direct = list(by_name.values())
        if base_tokens.count_tools_tokens(direct, model) <= budget:
            for shorter in variants[1:]:
                candidate = with_preview(direct, shorter)
                if base_tokens.count_tools_tokens(candidate, model) <= budget:
                    return candidate
            return direct

    required = [s for name, s in by_name.items() if name in keep]
    # 给延后加载的提示留空间。若必要项已超预算，交由请求层做最终检查。
    remaining = budget - base_tokens.count_tools_tokens(required, model) - 100
    priority = ("grep", "bash", "edit", "skill", "mcp_manage", "manage_capabilities", "question")
    # 工具的 token 数非负。必选项已耗尽空间时，不再逐个计算可选工具的开销。
    if remaining >= 0:
        for name in dict.fromkeys((*priority, *by_name)):
            if name in keep or name not in by_name:
                continue
            cost = base_tokens.count_tools_tokens([by_name[name]], model)
            if cost <= remaining:
                keep.add(name)
                remaining -= cost
    shown = []
    available = 220
    for name in by_name:
        if name in keep:
            continue
        if len(name) > available:
            break
        shown.append(name)
        available -= len(name) + 1
    hint = "另按需搜索：" + "、".join(shown) if shown else ""
    selected = [s for name, s in by_name.items() if name in keep]
    # 优先同时保留目录和本次延后项，按完整请求中的工具开销复核，不截断参数定义。
    options = ["\n".join(filter(None, (line, hint))) for line in variants]
    for extra in dict.fromkeys([*options, hint, *variants]):
        if not extra:
            continue
        candidate = with_preview(selected, extra)
        if base_tokens.count_tools_tokens(candidate, model) <= budget:
            return candidate
    return selected


def conversation_tools(schemas: list[dict], *, settings=None, direct_names=None, allow_mcp=True) -> list[dict]:
    """快照建立时只读取服务名，不建连、不启动 MCP SDK。"""
    from ..dependencies import base_settings

    cfg = settings if settings is not None else base_settings()
    if not allow_mcp or not cfg.mcp_enabled.value:
        schemas = [s for s in schemas if not s["function"]["name"].startswith("mcp__")]
    names = {s["function"]["name"] for s in schemas}
    servers = []
    if allow_mcp and cfg.mcp_enabled.value and "mcp_manage" in names and can_defer(names):
        from ..dependencies import extensions_manager

        manager = extensions_manager()
        if manager.is_initialized():
            servers = [
                s["name"] for s in manager.get_mcp_servers() if not s.get("enabled", True) and s.get("onDemand") is True
            ]
    summarize = direct_names is not None or cfg.tool_loading.value == "auto"
    return project_tools(schemas, cfg, servers=servers, direct_names=direct_names, summarize=summarize)
