"""按需公开契约成员，保留实例和注册表的所有权。"""

from drifox_zero.application import exports


def _agents(*args, **kwargs):
    from ..core.conversation.agent import AgentManager

    return AgentManager.get_instance(*args, **kwargs)


def _commands(*args, **kwargs):
    from ..core.commands.command_manager import CommandManager

    return CommandManager.get_instance(*args, **kwargs)


def _memory(*args, **kwargs):
    from ..core.conversation.memory_manager import MemoryManagerCore

    return MemoryManagerCore.get_instance(*args, **kwargs)


def _action_queue():
    from ..core.conversation import action_queue

    return exports(
        action_queue,
        "add_enqueue_observer",
        "get_action_queue",
        "register_immediate_handler",
        "remove_enqueue_observer",
        "submit_immediate",
        "unregister_immediate_handler",
    )


def _agent_policy():
    from ..core.conversation import agent

    return exports(agent, "Agent", "create_agent_manager")


def _builtin_commands():
    from ..core.commands import builtin_commands

    return exports(
        builtin_commands,
        "FunctionCommandHandlers",
        "commands_registered",
        "register_all_commands",
        "reload_agent_commands",
        "reload_all_commands",
        "reload_plugin_commands",
        "set_agent_command_enabled",
        rebind_command_shortcuts="_rebind_command_shortcuts",
    )


def _chat_engine():
    from ..core.engines import ui

    return exports(ui, "ChatEngine")


def _chat_session():
    from ..core.conversation import chat_session

    return exports(chat_session, "ChatSession", "SessionManager", "is_default_title")


def _command_parser():
    from ..core.commands import command_manager

    return exports(command_manager, "CommandManager", "CommandNeedDegrade", "CommandParameter", "CommandType")


def _dialogue_engine():
    from ..contracts import dialogue_engine

    return exports(dialogue_engine, "ClassEngineFactory", "ENGINE_SLOT_UI", "EngineFactory")


def _engine_registry():
    from ..registries import engine_registry

    return exports(engine_registry, "EngineRegistry", "create_engine_for_slot")


def _message_merge():
    from ..core.conversation import message_merge

    return exports(message_merge, "max_message_ts_ms", "merge_worker_messages")


def _messages():
    from ..core.conversation import message_content

    return exports(
        message_content,
        "append_text_block",
        "consolidate_messages",
        "content_to_markdown",
        "content_to_text",
        "counts_as_session_input",
        "ensure_content_blocks",
        "extract_reasoning_delta",
        "extract_subagent_quote_meta",
        "extract_team_quote_meta",
        "team_mail_envelope",
        "team_mail_content",
        "unanswered_team_mail",
        "find_turn_index",
        "get_user_round_ranges",
        "group_messages_for_display",
        "make_tool_result_block",
        "messages_to_responses_input",
        "normalize_artifact_items",
        "normalize_message",
        "normalize_tool_call",
        "strip_system_reminder",
        "tools_to_responses",
        "truncate_messages_at",
        "user_turn_id",
        build_api_tool_call="_build_api_tool_call",
        extract_content_for_api="_extract_content_for_api",
        extract_responses_content="_extract_responses_content",
        extract_text_content="_extract_text_content",
        is_hook_injected_team_mail="_is_hook_injected_team_mail",
        is_hook_message="_is_hook_message",
        prune_tool_content_for_api="_prune_tool_content_for_api",
    )


def _session_hooks():
    from ..core.conversation import backend

    return exports(
        backend,
        "get_session_storage",
        "reload_global_hooks",
        format_hook_output="_format_hook_output",
        inject_hook_to_session="_inject_hook_to_session",
        put_hook_message="_put_hook_message",
    )


def _clients_api():
    from ..services import clients

    return exports(clients, "Client")


def _message_content_api():
    from ..core.conversation import message_content

    return exports(
        message_content,
        "append_text_block",
        "consolidate_messages",
        "content_to_text",
        "normalize_artifact_items",
        "normalize_tool_call",
        "team_mail_content",
        "team_mail_envelope",
        "truncate_messages_at",
    )


def _session_io():
    from ..core.conversation import backend

    return exports(
        backend,
        "ChatBackend",
        "get_session_storage",
        internal_ack_hook_messages="_ack_hook_messages",
        internal_format_hook_output="_format_hook_output",
        internal_make_hook_message="_make_hook_message",
        internal_requeue_hook_messages="_requeue_hook_messages",
    )


def _session_options():
    from ..core.conversation import config

    return exports(config, "HookPolicy", "PermissionCache")


def _subagent_quote_api():
    from ..core.conversation import subagent_quote

    return exports(subagent_quote, "visible_reply")


def _command_manager_api():
    from ..core.commands import command_manager

    return exports(command_manager, "CommandManager", "CommandType")


def _history_edits(action, *args, **kwargs):
    from . import history_edits, team_history

    return {
        "persist_member": team_history.persist_member,
        "label_departing_member": team_history.label_departing_member,
        "clear_member": team_history.clear_member,
        "mail_was_responded": team_history.mail_was_responded,
        "last_assistant_text": team_history.last_assistant_text,
        "project": history_edits.project_for,
        "usage": history_edits.usage_for,
        "metadata": history_edits.metadata_for,
        "restore": history_edits.restore,
        "truncate": history_edits.truncate_messages_at_round,
        "compaction": history_edits.get_session_compaction_info,
        "save": history_edits.save_or_archive_session,
        "remove": history_edits.truncate_and_remove_round,
    }[action](*args, **kwargs)


def _session_directory(scope_id, sid):
    from .clients import by_scope

    client = by_scope(scope_id)
    if not client or not sid or not client.backend.owns_session(sid):
        return ""
    return client.backend.get_session_workdir(sid)


def register(services):
    services.provide("session_directory", _session_directory)
    services.provide("history_edits", _history_edits)
    services.provide("create_team_member", _create_team_member)
    services.provide("agents", _agents)
    services.provide("commands", _commands)
    services.provide("memory", _memory)
    services.interface("action_queue", _action_queue)
    services.interface("agent_policy", _agent_policy)
    services.interface("builtin_commands", _builtin_commands)
    services.interface("chat_engine", _chat_engine)
    services.interface("chat_session", _chat_session)
    services.interface("command_parser", _command_parser)
    services.interface("dialogue_engine", _dialogue_engine)
    services.interface("engine_registry", _engine_registry)
    services.interface("message_merge", _message_merge)
    services.interface("messages", _messages)
    services.interface("session_hooks", _session_hooks)
    services.interface("clients_api", _clients_api)
    services.interface("message_content_api", _message_content_api)
    services.interface("session_io", _session_io)
    services.interface("session_options", _session_options)
    services.interface("subagent_quote_api", _subagent_quote_api)
    services.interface("command_manager_api", _command_manager_api)


def _create_team_member(*args, **kwargs):
    from ..core.conversation.team_member import create_team_member

    return create_team_member(*args, **kwargs)
