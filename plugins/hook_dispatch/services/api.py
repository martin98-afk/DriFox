"""按需公开契约成员，保留实例和注册表的所有权。"""

from drifox_zero.application import exports


def _hook_events():
    from ..core.hooks import hook_manager

    return exports(
        hook_manager,
        "HookDecision",
        "HookManager",
        "HookMatchRule",
        "HOOK_EVENT_ORDER",
        "trigger_plugin_changed_hook",
    )


def _hook_policy():
    from ..contracts import hook_policy

    return exports(
        hook_policy,
        "HookDecision",
        "HookEvent",
        "BuildSystemPromptEvent",
        "PreUserMessageEvent",
        "PostUserMessageEvent",
        "PreAssistantMessageEvent",
        "PostAssistantMessageEvent",
        "PluginChangedEvent",
        "PostToolUseEvent",
        "PreToolUseEvent",
        "SessionStartEvent",
        "StopEvent",
        "TeamMailEvent",
    )


def _hook_policy_registry():
    from ..registries import hook_policy_registry

    return exports(hook_policy_registry, "HookPolicyRegistry")


def _hook_manager_api():
    from ..core.hooks import hook_manager

    return exports(
        hook_manager,
        "HookDecision",
        "HookManager",
        "merge_plugin_diffs_net_zero",
        internal_is_ui_thread="_is_ui_thread",
    )


def _hook_policy_api():
    from ..contracts import hook_policy

    return exports(
        hook_policy,
        "BuildSystemPromptEvent",
        "HookDecision",
        "HookEvent",
        "PluginChangedEvent",
        "PostAssistantMessageEvent",
        "PostToolUseEvent",
        "PostUserMessageEvent",
        "PreAssistantMessageEvent",
        "PreToolUseEvent",
        "PreUserMessageEvent",
        "SCOPE_MAIN",
        "SCOPE_SUBAGENT",
        "SessionStartEvent",
        "StopEvent",
    )


def _conversation_hooks():
    from .. import conversation_hooks

    return exports(
        conversation_hooks,
        "ConversationHooks",
        "interject",
        "session_event",
        member="_check_team_member",
        leader="_check_team_leader",
    )


def _tool_hooks():
    from .. import tool_hooks

    return exports(tool_hooks, "ToolHooks")


def register(services):
    services.interface("conversation_hooks", _conversation_hooks)
    services.interface("tool_hooks", _tool_hooks)
    services.interface("hook_events", _hook_events)
    services.interface("hook_policy", _hook_policy)
    services.interface("hook_policy_registry", _hook_policy_registry)
    services.interface("hook_manager_api", _hook_manager_api)
    services.interface("hook_policy_api", _hook_policy_api)
