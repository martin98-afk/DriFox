from ..bindings import factory


def register(services):
    services.register("subagent.run", factory("tool.ui_subagent_run"), surface="ui")
    services.register("workdir.read", factory("tool.ui_workdir_read"), surface="ui")
    services.register("workdir.write", factory("tool.ui_workdir_write"), surface="ui")
    services.register("project.workdir", factory("tool.ui_project_workdir"), surface="ui")
    services.register("branch.refresh", factory("tool.ui_branch_refresh"), surface="ui")
    services.register("workdir.write", factory("tool.ui_sync_working_directory"), surface="ui", legacy_key="sync_working_directory")
    services.register("tool.read", factory("tool.ui_tool_read"), surface="ui")
    services.register("tool.register", factory("tool.ui_tool_register"), surface="ui")
    services.register("tool.unregister", factory("tool.ui_tool_unregister"), surface="ui")
    services.register("tool.inject", factory("tool.ui_tool_inject"), surface="ui")
    services.register("team.dispatch", factory("tool.ui_team_dispatch"), surface="ui")
    services.register("team.read", factory("tool.ui_team_read"), surface="ui")
    services.register("process.policy", factory("tool.ui_process_policy"), surface="ui")
    services.register("process.start", factory("tool.ui_process_start"), surface="ui")
    services.register("mcp.register", factory("tool.ui_mcp_register"), surface="ui")
