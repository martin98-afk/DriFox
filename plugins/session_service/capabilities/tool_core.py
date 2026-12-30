from ..bindings import factory


def register(services):
    services.register("agent.read", factory("session.tool_agent_read"), surface="tool")
    services.register("agent.read", factory("session.tool_get_agent_prompt"), surface="tool", legacy_key="get_agent_prompt")
    services.register("session.read", factory("session.tool_session_read"), surface="tool")
    services.register("session.write", factory("session.tool_session_write"), surface="tool")
    services.register("session.interrupt", factory("session.tool_session_interrupt"), surface="tool")
    services.register("session.handoff", factory("session.tool_session_handoff"), surface="tool")
    services.register("session.new", factory("session.tool_session_new"), surface="tool")
    services.register("session.thread", factory("session.tool_session_thread"), surface="tool")
    services.register("session.send", factory("session.tool_session_send"), surface="tool")
    services.register("action.queue", factory("session.tool_action_queue"), surface="tool")
