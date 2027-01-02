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

        def provide(*names: str) -> None:
            """同名操作仍经过清单绑定，特殊路由单独装配。"""
            for name in names:
                services.provide(name, operation(f"tool.{name}"))

        services.provide("file_operations", file_operations)
        services.provide("file_changes", file_changes)
        provide("scoped", "settings_action", "catalog", "desktop_catalog")
        provide("capability_delivery", "capability_embeddings", "capability_index", "capability_management")
        provide("child_session", "command_runtime", "command_safety", "delivery_evidence")
        provide("resources", "facets", "invocations")
        provide("local_mcp_gateway", "lsp_manager", "lsp_settings")
        provide("mcp", "mcp_settings", "mcp_clients", "mcp_lsp_safety", "mcp_recovery", "mcp_sdk_bootstrap")
        provide("plugin_tool_loader", "process_job", "process_registry", "registry", "results")
        provide("sandbox", "sandbox_config", "schemas", "sdk_tool_registry", "security_settings")
        provide("subscribe_reloads", "team_members", "team_delivery", "team_mail_inject")
        teams = operation("tool.teams")
        services.provide("teams", teams)

        def report_member_activity(member_id, state):
            if state not in ("thinking", "streaming", "question", "idle"):
                return
            manager = teams()
            if manager.is_team_member(member_id):
                manager.set_member_runtime_status(member_id, "idle" if state == "idle" else "busy")

        services.provide("report_member_activity", report_member_activity)
        provide("template_manager", "template_types", "templates")
        provide("tool_arg_lines", "tool_call_parser", "tool_classifier", "tool_loading")
        provide("tool_metadata", "tool_names", "tool_permission_controller", "tool_result_persister")
        provide("turn_snapshot", "usage_hint", "workspace")
    elif services.surface == "ui":
        from ..capabilities.ui_core import register

        register(services)
    elif services.surface == "tool":
        from ..capabilities.tool_core import register

        register(services)
