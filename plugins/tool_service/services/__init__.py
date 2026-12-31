"""外部工具管理。入口只装配已声明的契约，不创建后台任务。"""


def register_system(services):
    from drifox_zero.capabilities.contributions import publish_contracts

    publish_contracts(services, "tool.implementation.register")
    from drifox_zero.loaders.registration import publish

    publish(services)
    from ..bindings import operation

    if services.surface == "runtime":
        from ..bindings import file_operations as records

        local = operation("tool.file_changes")
        scoped = ("available", "calls", "session", "rollback")

        def file_operations(action, scope, *args):
            if action not in scoped:
                raise ValueError(f"未知文件记录操作 {action}")
            return local(action, scope, *args)

        def file_changes(action, *args, **kwargs):
            # 窗口记录器在后台进程，快照比较和报告生成留在调用方的线程池。
            return (records if action in scoped else local)(action, *args, **kwargs)

        services.provide("file_operations", file_operations)
        services.provide("file_changes", file_changes)
        services.provide("scoped", operation("tool.scoped"))
        services.provide("settings_action", operation("tool.settings_action"))
        services.provide("catalog", operation("tool.catalog"))
        services.provide("capability_delivery", operation("tool.capability_delivery"))
        services.provide("capability_embeddings", operation("tool.capability_embeddings"))
        services.provide("capability_index", operation("tool.capability_index"))
        services.provide("capability_management", operation("tool.capability_management"))
        services.provide("child_session", operation("tool.child_session"))
        services.provide("command_runtime", operation("tool.command_runtime"))
        services.provide("command_safety", operation("tool.command_safety"))
        services.provide("delivery_evidence", operation("tool.delivery_evidence"))
        services.provide("resources", operation("tool.resources"))
        services.provide("facets", operation("tool.facets"))
        services.provide("invocations", operation("tool.invocations"))
        services.provide("local_mcp_gateway", operation("tool.local_mcp_gateway"))
        services.provide("lsp_manager", operation("tool.lsp_manager"))
        services.provide("lsp_settings", operation("tool.lsp_settings"))
        services.provide("mcp", operation("tool.mcp"))
        services.provide("mcp_clients", operation("tool.mcp_clients"))
        services.provide("mcp_lsp_safety", operation("tool.mcp_lsp_safety"))
        services.provide("mcp_recovery", operation("tool.mcp_recovery"))
        services.provide("mcp_sdk_bootstrap", operation("tool.mcp_sdk_bootstrap"))
        services.provide("plugin_tool_loader", operation("tool.plugin_tool_loader"))
        services.provide("process_job", operation("tool.process_job"))
        services.provide("process_registry", operation("tool.process_registry"))
        services.provide("registry", operation("tool.registry"))
        services.provide("results", operation("tool.results"))
        services.provide("sandbox", operation("tool.sandbox"))
        services.provide("sandbox_config", operation("tool.sandbox_config"))
        services.provide("schemas", operation("tool.schemas"))
        services.provide("sdk_tool_registry", operation("tool.sdk_tool_registry"))
        services.provide("security_settings", operation("tool.security_settings"))
        services.provide("subscribe_reloads", operation("tool.subscribe_reloads"))
        services.provide("team_members", operation("tool.team_members"))
        teams = operation("tool.teams")
        services.provide("teams", teams)

        def report_member_activity(member_id, state):
            if state not in ("thinking", "streaming", "question", "idle"):
                return
            manager = teams()
            if manager.is_team_member(member_id):
                manager.set_member_runtime_status(member_id, "idle" if state == "idle" else "busy")

        services.provide("report_member_activity", report_member_activity)
        services.provide("template_manager", operation("tool.template_manager"))
        services.provide("template_types", operation("tool.template_types"))
        services.provide("templates", operation("tool.templates"))
        services.provide("tool_arg_lines", operation("tool.tool_arg_lines"))
        services.provide("tool_call_parser", operation("tool.tool_call_parser"))
        services.provide("tool_classifier", operation("tool.tool_classifier"))
        services.provide("tool_loading", operation("tool.tool_loading"))
        services.provide("tool_metadata", operation("tool.tool_metadata"))
        services.provide("tool_names", operation("tool.tool_names"))
        services.provide("tool_permission_controller", operation("tool.tool_permission_controller"))
        services.provide("tool_result_persister", operation("tool.tool_result_persister"))
        services.provide("turn_snapshot", operation("tool.turn_snapshot"))
        services.provide("usage_hint", operation("tool.usage_hint"))
        services.provide("workspace", operation("tool.workspace"))
    elif services.surface == "ui":
        from ..capabilities.ui_core import register

        register(services)
    elif services.surface == "tool":
        from ..capabilities.tool_core import register

        register(services)
