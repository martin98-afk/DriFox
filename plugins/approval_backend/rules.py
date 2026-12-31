"""按回合绑定权限策略，统一解释角色授权与不可见工具。"""

import fnmatch
from typing import Any, Dict, List, Optional, Union

from loguru import logger

from .dependencies import tool_names, tools_registry


def bind_checker(strategy, *, interactive=None, permissions=None):
    if strategy == "interactive" and callable(interactive):
        return interactive
    if strategy == "auto_allow":
        return lambda name, args: "allow"
    if strategy == "agent_config":
        return _agent_checker(permissions or {})
    # 未知策略和缺失的审批通道均不能提升权限。
    return lambda name, args: "deny"


def _agent_checker(permissions):
    """按 Agent 配置检查，ask 视为 deny"""
    resolver = PermissionResolver(permissions, {}, {})

    def check(tool_name: str, arguments: dict) -> str:
        # 团队工具：无条件放行（schema 层已按团队身份过滤，执行层不再拦截）

        if tool_name in tools_registry().team_only_tools():
            return "allow"
        # 权限参数适配（与 UI 引擎同口径）：bash 用 command、read 用 filePath...
        try:
            mode, arg = tools_registry().permission_resolve_args(tool_name, arguments or {})
        except Exception:
            mode, arg = "plain", ""
        if mode == "task":
            result = resolver.resolve_task(arg)
        elif arg:
            result = resolver.resolve(tool_name, arg)
        else:
            result = resolver.resolve(tool_name)
        if result == "ask":
            return "deny"
        return result

    return check


class PermissionResolver:
    """
    工具权限解析器

    根据配置解析工具调用的权限判定（allow/ask/deny）。

    解析优先级（从高到低）：
    1. agent-specific permission_config 中的工具名
    2. agent-specific permission_config 中的通配符 `*`
    3. DEFAULT_PERMISSIONS 中定义的默认规则

    设计：
    - 用于智能体级别的权限解析（仅限 agent.yaml 中配置了 permission_config 的智能体）
    - 全局级别的权限解析直接由 AuthService 处理（不在此类）
    - 内部使用缓存避免重复解析同名工具
    """

    DEFAULT_PERMISSIONS = {
        "*": "allow",
        "read": "allow",
        "edit": "allow",
        "write": "allow",
        "multi_edit": "allow",
        "glob": "allow",
        "grep": "allow",
        "list": "allow",
        "bash": "allow",
        "task": "allow",
        "skill": "allow",
        "webfetch": "allow",
        "websearch": "allow",
        "todoread": "allow",
        "todowrite": "allow",
        "mcp_manage": "allow",
        "mcp_list_servers": "allow",  # 旧工具名（历史 agent 配置仍指向它，registry alias 兼容）
        "mcp": "allow",  # MCP 工具前缀匹配
    }

    def __init__(
        self,
        permission_config: Dict[str, Any],
        global_config: Optional[Dict[str, Any]] = None,
        tools_config: Optional[Union[Dict[str, bool], List[str]]] = None,
    ) -> None:
        self._config = permission_config
        self._global = global_config or {}
        if tools_config is None:
            self._tools_config: Dict[str, bool] = {}
        elif isinstance(tools_config, list):
            self._tools_config = {
                tool_names.ToolNameMapper.to_native(t): True
                for t in tools_config
                if tool_names.ToolNameMapper.is_known(t)
            }
        else:
            self._tools_config = {
                tool_names.ToolNameMapper.to_native(k): v
                for k, v in tools_config.items()
                if tool_names.ToolNameMapper.is_known(k)
            }
        self._cache: Dict[tuple, str] = {}
        self._task_cache: Dict[str, str] = {}

    def resolve(self, tool: str, pattern: str | list[str] = "*") -> str:
        # 批量名称逐项复用单项规则及缓存，整次调用按最严格的结果审批。
        if isinstance(pattern, list):
            if not pattern or not all(isinstance(item, str) and item.strip() for item in pattern):
                return "deny"
            decisions = {self.resolve(tool, item) for item in pattern}
            if "deny" in decisions:
                return "deny"
            return "ask" if "ask" in decisions else "allow"

        tool = tool_names.ToolNameMapper.to_native(tool)
        cache_key = (tool, pattern)
        if cache_key in self._cache:
            return self._cache[cache_key]

        # 白名单语义：如果 tools 非空，未列出的工具全部拒绝
        if self._tools_config:
            if tool in self._tools_config:
                result = "allow" if self._tools_config[tool] else "deny"
                self._cache[cache_key] = result
                return result
            else:
                # 工具不在白名单中 → 拒绝
                self._cache[cache_key] = "deny"
                return "deny"

        # tools 为空 → 退回到权限配置和默认行为
        if "*" in self._tools_config:
            # 这条路径现在不可达（上面非空已返回），保留用于日志兼容
            result = "allow" if self._tools_config.get("*", True) else "deny"
            self._cache[cache_key] = result
            return result

        rules = self._collect_rules(tool)

        result = self._match_rules(pattern, rules)
        self._cache[cache_key] = result
        return result

    def resolve_task(self, subagent_name: str) -> str:
        if subagent_name in self._task_cache:
            return self._task_cache[subagent_name]

        rules = self._collect_rules("task")

        if not rules:
            rules = [("*", self.DEFAULT_PERMISSIONS.get("task", "allow"))]

        result = self._match_rules(subagent_name, rules)
        self._task_cache[subagent_name] = result
        return result

    def _collect_rules(self, tool: str) -> List[tuple]:
        rules = []

        # 遍历所有 key 的别名变体，保证匹配
        for config in (self._global, self._config):
            tool_config = self._get_any_key(config, tool)
            if tool_config == {} and tool.startswith("mcp__"):
                tool_config = self._get_any_key(config, "mcp")
            if tool_config == {}:
                # 【修复】_get_any_key 返回 {} 表示该 tool 在 config 中没有具体规则。
                # 此时收集通配符 `*` 配置作为兜底（_get_any_key 不处理通配符 key），
                # 解决 `permission: {"*": "deny"}` 这类配置被静默吞掉的问题。
                # 关键：必须在"非空 dict"分支之前判断，否则空 dict 会被当作嵌套规则处理。
                if "*" in config and not isinstance(config["*"], dict):
                    rules.append(("*", config["*"]))
            elif isinstance(tool_config, str):
                # 字符串值：该 tool 的精确规则
                rules.append(("*", tool_config))
            elif isinstance(tool_config, dict):
                # 非空 dict 值：嵌套 pattern 规则
                for k, v in tool_config.items():
                    rules.append((k, v))

        return rules

    @staticmethod
    def _get_any_key(d: dict, native_key: str) -> object:
        """从字典中获取指定键的值，支持原生名查找（兼容大小写别名）

        优先精确匹配，然后尝试别名匹配。
        """
        # 先尝试精确匹配
        if native_key in d:
            return d[native_key]
        # 再尝试原生名匹配（如果 native_key 本身是别名，先转原生）
        native = tool_names.ToolNameMapper.to_native(native_key)
        if native in d:
            return d[native]
        # 遍历所有 key 做别名匹配
        for k in d:
            if tool_names.ToolNameMapper.to_native(k) == native:
                return d[k]
        return {}

    def _match_rules(self, pattern: str, rules: List[tuple]) -> str:
        if not rules:
            return self.DEFAULT_PERMISSIONS.get("*", "allow")

        last_match = None
        for key, value in rules:
            if key == "*" or self._glob_match(pattern, key):
                last_match = value

        if last_match:
            return last_match

        return self.DEFAULT_PERMISSIONS.get("*", "allow")

    def _glob_match(self, text: str, pattern: str) -> bool:
        return fnmatch.fnmatch(text, pattern)


# ========== P1-2：schema 按角色裁剪 ==========
# 只读 agent 的静态 permission/tools，同 (agent, 注册表版本) 内输出确定；
# 运行态权限仍由执行层实时拦截，UI 开关不参与本层。
_DENIED_CACHE: Dict[tuple, frozenset] = {}
_DENIED_CACHE_MAX = 64


def _perm_fingerprint(obj) -> str:
    """权限/工具配置的内容指纹（缓存键用；值可能是嵌套 dict，不能直接 hash）。"""
    try:
        import orjson

        return orjson.dumps(obj, option=orjson.OPT_SORT_KEYS).decode()
    except Exception:
        return repr(obj)


def resolve_denied_tools(agent_manager, agent_name: str, global_permission: Optional[Dict] = None) -> frozenset:
    """当前 agent 明确 deny 的工具名集合（原生小写；MCP 以 "mcp" 代表全体）。

    MCP 仅 schema 层保守探测：probe="mcp"；执行层仍按全名判定 → 少给但可调。
    key 禁用 id()（会被复用），用内容指纹 + registry version。
    """
    agent = agent_manager.get_agent(agent_name) if agent_manager else None
    if agent is None:
        return frozenset()
    permission = getattr(agent, "permission", None) or {}
    tools_cfg = getattr(agent, "tools", None) or {}
    if not isinstance(permission, dict) or not isinstance(tools_cfg, dict):
        return frozenset()

    registry = tools_registry()
    key = (
        agent_name,
        registry.version(),
        _perm_fingerprint(permission),
        _perm_fingerprint(global_permission or {}),
        _perm_fingerprint(tools_cfg),
    )
    hit = _DENIED_CACHE.get(key)
    if hit is not None:
        return hit
    resolver = PermissionResolver(permission, global_permission or {}, tools_cfg)
    denied = set()
    # 已连接 MCP 的定义由会话动态注入，未必有本地注册项。
    if resolver.resolve("mcp") == "deny":
        denied.add("mcp")
    for permissions in (permission, global_permission or {}):
        for name in permissions:
            if isinstance(name, str) and name.lower().startswith("mcp__") and resolver.resolve(name) == "deny":
                denied.add(name.lower())
    for reg in registry.list():
        native = tool_names.ToolNameMapper.to_native(reg.name).lower()
        probe = "mcp" if native.startswith("mcp__") else native
        if resolver.resolve(probe) == "deny":
            denied.add(probe)
    val = frozenset(denied)
    if len(_DENIED_CACHE) >= _DENIED_CACHE_MAX:
        _DENIED_CACHE.clear()
    _DENIED_CACHE[key] = val
    return val


def resolve_session(tool_name: str, arguments: dict, *, controller, session_manager, agent_manager, agent_name) -> str:
    # 团队工具无条件放行
    # 团队工具在 schema 层已按 is_in_team 过滤（get_agent_tools_schema），
    # 仅团队成员可见。因此到执行层的工具调用必然来自团队成员，
    # 无需再经过工具开关和 Agent 权限检查，直接放行。
    # 与角色裁剪互补：schema 层还按 agent 静态 permission/tools 裁 deny
    # （resolve_denied_tools），运行态权限仍由本函数实时拦，两层不重叠。

    if tool_name in tools_registry().team_only_tools():
        return "allow"
    # ========== 工具开关过滤（优先于 Agent 权限检查） ==========
    # 前移至此以接入 PermissionStrategy.INTERACTIVE 的 ask/deny 对话框机制。
    # 此前在 ToolResources 中检查，"ask" 只能返回错误文本，无法弹出确认对话框。
    # 数据源：per-window controller (多窗口隔离) → 兜底：全局 Settings
    check_name = tool_name
    if tool_name.startswith("mcp__"):
        parts = tool_name.split("__", 2)
        check_name = parts[2] if len(parts) > 2 else tool_name

    # 会话级团队角色（metadata.agent）：成员会话的权限属于会话自身，不能依赖
    # 窗口级 controller 的 active 层——同窗口其它会话绑定/切换角色会覆盖它，
    # 让后台运行中的会话（建团开成员会话时尤甚）工具短暂被误禁。
    session_role = ""
    try:
        from .dependencies import tools_team_members

        _sess = session_manager.get_current_session() if session_manager is not None else None
        if _sess is not None:
            session_role = str(tools_team_members.session_agent(_sess) or "")
    except Exception:
        session_role = ""

    policies: Dict[str, str] = {}
    use_controller_layer = False
    if controller is not None:
        active_agent = str(controller.get_active_agent_name() or "")
        engine_role = str(agent_name or "")
        # 窗口 controller 的 active 层属于当前绑定会话：与引擎角色一致或处于
        # 用户模式（无激活角色，active==user 偏好）时可用；否则退回用户偏好层。
        use_controller_layer = (not active_agent) or active_agent == engine_role
        if use_controller_layer:
            toggles = controller.get_toggles()
            behavior = controller.get_behavior()
        else:
            toggles = controller.get_user_toggles()
            behavior = controller.get_user_behavior()
            policies = controller.get_user_tool_policies()
    else:
        # 兜底：全局 Settings（API 模式等无 controller 的场景）
        from .dependencies import base_settings

        settings = base_settings()
        toggles = dict(settings.tool_toggles.value)
        behavior = settings.tool_off_behavior.value
        policies = dict(settings.tool_permission_policy.value)

    is_enabled = toggles.get(check_name, True)
    if not is_enabled:
        # per-tool 关闭策略优先，缺失回退全局 behavior（ask/deny 由 INTERACTIVE 策略驱动对话框）
        from .dependencies import tool_permission_controller

        policy = tool_permission_controller.resolve_tool_off_policy(
            check_name,
            controller if use_controller_layer else None,
            policies,
            behavior,
        )
        logger.info(f"[ToolToggle] tool={tool_name} check_name={check_name} enabled=False policy={policy}")
        return policy
    # ★ T28：UI 显式开启（用户调整过该工具）→ UI 为准，放行（跳过模板 deny）
    # 与子智能体 _check_ui_tool_permission 语义一致："UI 覆盖模板"
    # 本地同名工具的显式开启不能代替 MCP 工具的角色授权。
    if (
        controller is not None
        and use_controller_layer
        and check_name == tool_name
        and controller.is_user_modified(check_name)
    ):
        logger.debug(f"[ToolToggle] tool={tool_name} 用户显式开启，放行（覆盖模板）")
        return "allow"
    # ========== 工具开关过滤结束 ==========

    if not agent_manager or not agent_name:
        return "allow"

    # ★ 方案 B：agent 模板仅在 agent 命令激活时拦截。
    # 用户点「↺ 恢复」(restore_user) / 未激活 agent 时，权限完全由
    # UI 开关(user toggles)控制，不再受 _current_agent(团队角色 /
    # UI 切换角色)的 permission 模板限制——否则恢复后执行行为与
    # agent 激活期间一致，用户感觉"权限控制没生效"。
    # 例外：团队会话自带角色（session_role 非空）→ 始终按本会话角色模板判定，
    # 不受窗口 controller 当前激活角色/用户模式切换影响。
    if not session_role and controller is not None:
        if not controller.is_agent_active() or not use_controller_layer:
            return "allow"

    try:
        agent = agent_manager.get_agent(agent_name)
        if not agent:
            logger.warning(f"[_check_tool_permission] Agent not found: {agent_name}")
            return "allow"

        perm_resolver = PermissionResolver(agent.permission, {}, agent.tools)
        result = perm_resolver.resolve(tool_name)
        # 每次工具调用都会走这里：allow 是常态，降 DEBUG；deny/ask 才留 INFO。
        _perm_log = logger.debug if result == "allow" else logger.info
        _perm_log(f"[_check_tool_permission] agent={agent_name}, tool={tool_name}, result={result}")

        # 权限参数提取由工具插件声明（metadata）驱动，主程序不写死工具名；
        # 统一走 registry.permission_resolve_args（与子智能体/CLI 同口径）
        try:
            _mode, _arg = tools_registry().permission_resolve_args(tool_name, arguments)
        except Exception:
            _mode, _arg = "plain", ""
        if _mode == "task":
            return perm_resolver.resolve_task(_arg)
        if _arg:
            return perm_resolver.resolve(tool_name, _arg)
        return perm_resolver.resolve(tool_name)

    except Exception as e:
        logger.warning(f"[Permission] Permission check error: {e}")
        return "deny"
