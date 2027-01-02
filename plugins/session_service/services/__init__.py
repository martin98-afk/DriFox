"""全局会话管理。入口只装配已声明的契约，不创建后台任务。"""


def _session_reader(pool, session_id: str, *fields: str):
    """只传递一次绑定的会话读取操作。拒绝后端切换到其它会话和暴露 extras 加载器。"""
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError("需要有效的会话 ID")
    if not fields or set(fields) - {"session_id", "name", "messages", "system_prompt"}:
        raise ValueError("需要指定允许读取的会话字段")
    read = pool.restrict("session.read")["session.read"]
    sid = session_id.strip()

    def snapshot():
        from copy import deepcopy

        data = read(session_id=sid)
        if data.get("session_id") != sid:
            raise LookupError("目标会话已失效")
        return {key: deepcopy(data[key]) for key in fields if key in data}

    return snapshot


def _agent_presets(resolve):
    from copy import deepcopy

    def read(name=None):
        manager = resolve()
        if name is None:
            return [a.name for a in manager.list_agents() if a.name]
        agent = manager.get_agent(name)
        if agent is None:
            return None
        return {
            "name": agent.name,
            "tools": deepcopy(getattr(agent, "tools", None)),
            "permission": deepcopy(dict(getattr(agent, "permission", {}) or {})),
        }

    return read


def register_system(services):
    from drifox_zero.capabilities.contributions import publish_contracts

    publish_contracts(services, "session.implementation.register")
    from drifox_zero.loaders.registration import publish

    publish(services)
    from ..bindings import factory, operation, activity_service

    if services.surface == "runtime":
        from ..bindings import worker_directory

        services.provide("worker_directory", operation("session.session_directory"))
        services.provide("session_directory", worker_directory)
        services.provide("history_edits", operation("session.history_edits"))
        services.provide("create_team_member", operation("session.create_team_member"))
        services.provide("session_reader", _session_reader)
        services.provide("action_queue", operation("session.action_queue"))
        services.provide("activity", activity_service)
        services.provide("agent_policy", operation("session.agent_policy"))
        services.provide("agents", operation("session.agents"))
        services.provide("agent_presets", _agent_presets(operation("session.agents")))
        services.provide("builtin_commands", operation("session.builtin_commands"))
        services.provide("chat_engine", operation("session.chat_engine"))
        services.provide("projection", operation("session.projection"))
        services.provide("chat_session", operation("session.chat_session"))
        services.provide("clients_api", operation("session.clients_api"))
        services.provide("command_manager_api", operation("session.command_manager_api"))
        services.provide("command_parser", operation("session.command_parser"))
        services.provide("commands", operation("session.commands"))
        services.provide("dialogue_engine", operation("session.dialogue_engine"))
        services.provide("engine_registry", operation("session.engine_registry"))
        services.provide("memory", operation("session.memory"))
        services.provide("message_content_api", operation("session.message_content_api"))
        services.provide("message_merge", operation("session.message_merge"))
        services.provide("messages", operation("session.messages"))
        from ..connection import connect, activity
        from ..window_actions import resolve

        services.provide("window_actions", resolve)
        from ..bindings import observe_members, open_client

        services.provide("connect", connect)
        services.provide("client_activity", activity)
        services.provide("observe_members", observe_members)
        services.provide("open_client", open_client)
        _state = operation("session.session_state")
        _command = operation("session.session_command")
        services.provide("session_command", _command)
        services.provide("session_hooks", operation("session.session_hooks"))
        services.provide("session_io", operation("session.session_io"))
        services.provide("session_options", operation("session.session_options"))
        services.provide("session_state", _state)
        services.provide("session_subscribe", operation("session.session_subscribe"))
        services.provide("subagent_quote_api", operation("session.subagent_quote_api"))
    elif services.surface == "ui":
        services.register("agent.read", factory("session.ui_agent_read"))
        services.register("agent.read", factory("session.ui_get_agent_prompt"), legacy_key="get_agent_prompt")
        services.register("engine.stack", factory("session.ui_engine_stack"))
        services.register("engine.session", factory("session.ui_engine_session"))
        services.register("engine.session.resume", factory("session.ui_engine_session_resume"))
        services.register("session.read", factory("session.ui_session_read"))
        services.register("session.list", factory("session.ui_session_list"))
        services.register("session.invalidate", factory("session.ui_session_invalidate"))
        services.register("session.write", factory("session.ui_session_write"))
        services.register("session.persist", factory("session.ui_session_persist"))
        services.register("session.interrupt", factory("session.ui_session_interrupt"))
        services.register("session.new", factory("session.ui_session_new"))
        services.register("session.thread", factory("session.ui_session_thread"))
        services.register("session.message_action", factory("session.ui_session_message_action"))
        services.register("session.send", factory("session.ui_session_send"))
        services.register("session.library", factory("session.ui_session_library"))
        services.register("session.command", factory("session.ui_session_command"))
        services.register("session.state", factory("session.ui_session_state"))
        services.register("session.events", factory("session.ui_session_events"))
        background_session = factory("session.ui_session_background")
        services.register("session.background", background_session)
    elif services.surface == "tool":
        from ..capabilities.tool_core import register

        register(services)
