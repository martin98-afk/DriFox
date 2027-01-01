"""主对话工具定义的加载策略。只缩减已获准的快照，执行仍由宿主审批。"""

from collections.abc import Iterable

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


def project_tools(
    schemas: list[dict], settings, *, direct_names=None
) -> list[dict]:
    """只保留常驻和固定工具，不把按需目录放进模型请求。缺少任一中转工具时保留原列表。"""
    if not getattr(getattr(settings, "ai_capability_management", None), "value", False):
        schemas = [s for s in schemas if s["function"]["name"] not in ("manage_capabilities", "manage_settings")]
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
    else:
        return list(schemas)
    visible = [s for s in schemas if s["function"]["name"] in direct]
    # 仅在本次授权的工具集中说明桌面配置入口，避免与项目文件搜索混淆。不改变注册表或其他会话。
    if "drifox_settings" in names and "drifox_settings" not in direct:
        for i, schema in enumerate(visible):
            fn = schema["function"]
            if fn["name"] == "tool_search":
                hint = (
                    "DriFox 桌面设置与插件配置先用 tool_names=['drifox_settings'] 获取定义。"
                    "供应商和模型配置由它的 scope=models 统一列出。只有明确查项目文件时才用文件工具。"
                )
                visible[i] = dict(schema, function=dict(fn, description=hint + fn.get("description", "")))
                break
    return visible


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
    required = [s for name, s in by_name.items() if name in keep]
    remaining = budget - base_tokens.count_tools_tokens(required, model)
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
    return [s for name, s in by_name.items() if name in keep]


def conversation_tools(
    schemas: list[dict], *, settings=None, direct_names=None, allow_mcp=True, compact=False
) -> list[dict]:
    """会话快照只投影已获准的定义，不提前读取或公布服务目录。"""
    from ..dependencies import base_settings

    cfg = settings if settings is not None else base_settings()
    if not allow_mcp or not cfg.mcp_enabled.value:
        schemas = [s for s in schemas if not s["function"]["name"].startswith("mcp__")]
    tools = project_tools(schemas, cfg, direct_names=direct_names)
    if compact and direct_names is None and cfg.tool_loading.value == "auto":
        if can_defer(s["function"]["name"] for s in tools):
            deferred = {"show_artifacts", "mcp_manage"} - pinned_names(cfg)
            return [s for s in tools if s["function"]["name"] not in deferred]
    return tools
