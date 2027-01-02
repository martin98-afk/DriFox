"""按需公开契约成员，保留实例和注册表的所有权。"""


def _agents(*args, **kwargs):
    from ..core.conversation.agent import AgentManager

    return AgentManager.get_instance(*args, **kwargs)


def _commands(*args, **kwargs):
    from ..core.commands.command_manager import CommandManager

    return CommandManager.get_instance(*args, **kwargs)


def _memory(*args, **kwargs):
    from ..core.conversation.memory_manager import MemoryManagerCore

    return MemoryManagerCore.get_instance(*args, **kwargs)


def _history_edits(action, *args, **kwargs):
    from . import history_contracts, history_edits, session_access, team_access, team_history, team_identity, team_restore, team_round

    return {
        "history_set_pinned": history_contracts.set_pinned,
        "history_move": history_contracts.move,
        "history_archive": history_contracts.archive,
        "archive_one_v1": history_contracts.archive_one_v1,
        "open_history_v1": history_contracts.open_history_v1,
        "history_manual_title": history_contracts.manual_title,
        "history_generated_title": history_contracts.generated_title,
        "history_archive_version": history_contracts.archive_version,
        "history_delete_archive": history_contracts.delete_archive,
        "history_import": history_contracts.import_history,
        "history_restore_archive": history_contracts.restore_archive,
        "history_rename_legacy_archive": history_contracts.rename_legacy_archive,
        "history_reads": history_contracts.history_reads,
        "hover_summary": history_contracts.hover_summary,
        "empty_session": history_edits.empty_session,
        "save_decision": history_edits.save_decision,
        "temporary_rows": history_edits.temporary_rows,
        "team_fields": history_edits.team_fields,
        "commit_history": history_edits.commit_history,
        "save_local": history_edits.save_local,
        "flush_history": history_edits.flush_history,
        "merge_metadata": history_edits.merge_metadata,
        "navigation_record": session_access.navigation_record,
        "team_identity_view": team_identity.view,
        "restore_team_identity": team_identity.restore_identity,
        "team_successor": team_restore.successor,
        "team_member_options": team_round.member_options,
        "team_spawn": team_round.spawn,
        "team_new_task": team_round.new_task,
        "team_restore": team_restore.restore,
        "team_mail_target": team_access.mail_target,
        "team_history_target": team_access.history_target,
        "team_origin": team_access.origin,
        "persist_member": team_history.persist_member,
        "label_departing_member": team_history.label_departing_member,
        "clear_member": team_history.clear_member,
        "mail_was_responded": team_history.mail_was_responded,
        "last_assistant_text": team_history.last_assistant_text,
        "project": history_edits.project_for,
        "usage": history_edits.usage_for,
        "metadata": history_edits.metadata_for,
        "restore": history_edits.restore,
        "delete_current": history_contracts.delete_current,
        "settle_pinned_draft": history_edits.settle_pinned_draft,
        "discard_empty": history_edits.discard_empty,
        "removed_messages": history_edits.removed_messages,
        "branch_selection": history_edits.branch_selection,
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
    publish_module = services.local_interfaces(register)
    services.provide("session_directory", _session_directory)
    services.provide("history_edits", _history_edits)
    services.provide("create_team_member", _create_team_member)
    services.provide("agents", _agents)
    services.provide("commands", _commands)
    services.provide("memory", _memory)
    publish_module(
        "action_queue",
        "..core.conversation.action_queue",
        "add_enqueue_observer",
        "get_action_queue",
        "register_immediate_handler",
        "remove_enqueue_observer",
        "submit_immediate",
        "unregister_immediate_handler",
    )
    publish_module("agent_policy", "..core.conversation.agent", "Agent", "create_agent_manager")
    publish_module(
        "builtin_commands",
        "..core.commands.builtin_commands",
        "FunctionCommandHandlers",
        "commands_registered",
        "global_hotkey",
        "shortcut_plan",
        "register_card",
        "command_origin",
        "resolve_binding",
        "bind_ui_command",
        "unbind_ui_command",
        "command_directory",
        "label_catalog",
        "shortcut_directory",
        "load_ui_command_shortcuts",
        "save_ui_command_shortcut",
        "update_ui_command_shortcuts",
        "register_all_commands",
        "reload_agent_commands",
        "reload_all_commands",
        "reload_plugin_commands",
        "set_agent_command_enabled",
        rebind_command_shortcuts="_rebind_command_shortcuts",
    )
    publish_module("chat_engine", "..core.engines.ui", "ChatEngine")
    publish_module(
        "chat_session", "..core.conversation.chat_session", "ChatSession", "SessionManager", "is_default_title"
    )
    publish_module(
        "command_parser",
        "..core.commands.command_manager",
        "detail",
        "has_parameters",
        "fallback_prompt",
        "clear_turn_prompt",
        "stage_command",
        "stage_skill",
        "take_turn_prompt",
        "restore_turn_prompt",
        "parse_input",
        "resolve_token",
        "parse_suffixed_name",
        "parse_command_name",
        "parse_active_params",
        "CommandNeedDegrade",
        "CommandParameter",
        "CommandType",
    )
    publish_module(
        "dialogue_engine", "..contracts.dialogue_engine", "ClassEngineFactory", "ENGINE_SLOT_UI", "EngineFactory"
    )
    publish_module("engine_registry", "..registries.engine_registry", "EngineRegistry", "create_engine_for_slot")
    publish_module(
        "projection", ".session_projection", "branch_preview", "from_record", "default_title",
        "count_inputs", "contains_input", "accepts_snapshot", "merge", "window_v1", "creation_v1",
    )
    publish_module("message_merge", "..core.conversation.message_merge", "max_message_ts_ms", "merge_worker_messages")
    publish_module(
        "messages",
        "..core.conversation.message_content",
        "VALID_MESSAGE_ROLES",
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
        "team_mail_hook_content",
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
    publish_module(
        "session_hooks",
        "..core.conversation.backend",
        "get_session_storage",
        "reload_global_hooks",
        format_hook_output="_format_hook_output",
        put_hook_message="_put_hook_message",
    )
    publish_module("clients_api", "..services.clients", "Client")
    publish_module(
        "message_content_api",
        "..core.conversation.message_content",
        "append_text_block",
        "consolidate_messages",
        "content_to_text",
        "normalize_artifact_items",
        "normalize_tool_call",
        "team_mail_content",
        "team_mail_envelope",
        "truncate_messages_at",
    )
    publish_module(
        "session_io",
        "..core.conversation.backend",
        "ChatBackend",
        "get_session_storage",
        internal_ack_hook_messages="_ack_hook_messages",
        internal_format_hook_output="_format_hook_output",
        internal_make_hook_message="_make_hook_message",
        internal_requeue_hook_messages="_requeue_hook_messages",
    )
    publish_module("session_options", "..core.conversation.config", "HookPolicy", "PermissionCache")
    publish_module("subagent_quote_api", "..core.conversation.subagent_quote", "visible_reply")
    publish_module("command_manager_api", "..core.commands.command_manager", "CommandManager", "CommandType")


def _create_team_member(*args, **kwargs):
    from ..core.conversation.team_member import create_team_member

    return create_team_member(*args, **kwargs)
