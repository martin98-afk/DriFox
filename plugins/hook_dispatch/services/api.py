"""按需公开契约成员，保留实例和注册表的所有权。"""


def register(services):
    publish_module = services.local_interfaces(register)
    publish_module(
        "conversation_hooks",
        "..conversation_hooks",
        "ConversationHooks",
        "interject",
        "session_event",
        member="_check_team_member",
        leader="_check_team_leader",
    )
    publish_module("tool_hooks", "..tool_hooks", "ToolHooks")
    publish_module(
        "hook_events",
        "..core.hooks.hook_manager",
        "HookDecision",
        "HookManager",
        "HookMatchRule",
        "HOOK_EVENT_ORDER",
        "trigger_plugin_changed_hook",
    )
    publish_module(
        "hook_policy",
        "..contracts.hook_policy",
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
    publish_module("hook_policy_registry", "..registries.hook_policy_registry", "HookPolicyRegistry")
    publish_module(
        "hook_manager_api",
        "..core.hooks.hook_manager",
        "HookDecision",
        "HookManager",
        "merge_plugin_diffs_net_zero",
        internal_is_ui_thread="_is_ui_thread",
    )
    publish_module(
        "hook_policy_api",
        "..contracts.hook_policy",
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
