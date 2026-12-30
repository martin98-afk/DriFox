from ..bindings import factory


def register(services):
    services.register("workdir.read", factory("tool.tool_workdir_read"), surface="tool")
    services.register("tool.read", factory("tool.tool_tool_read"), surface="tool")
    services.register("capability.manage", factory("tool.tool_capability_manage"), surface="tool")
    services.register("tool.register", factory("tool.tool_tool_register"), surface="tool")
    services.register("tool.unregister", factory("tool.tool_tool_unregister"), surface="tool")
    services.register("tool.inject", factory("tool.tool_tool_inject"), surface="tool")
    services.register("team.read", factory("tool.tool_team_read"), surface="tool")
    services.register("team.send", factory("tool.tool_team_send"), surface="tool")
    services.register("team.manage", factory("tool.tool_team_manage"), surface="tool")
    services.register("team.spawn", factory("tool.tool_team_spawn"), surface="tool")
    services.register("lsp.query", factory("tool.tool_lsp_query"), surface="tool")
    services.register("mcp.call", factory("tool.tool_mcp_call"), surface="tool")
    services.register("subagent.run", factory("tool.tool_subagent_run"), surface="tool")
    services.register("process.policy", factory("tool.tool_process_policy"), surface="tool")
    services.register("process.start", factory("tool.tool_process_start"), surface="tool")
