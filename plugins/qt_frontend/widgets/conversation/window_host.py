"""主窗口共享成员的静态类型，按实现所在类分组。

在类型检查时复用主窗口提供的签名，避免复制各模块的参数和返回值声明。
运行时混入仍然直接继承 object，保持 Qt 方法查找和信号注册顺序。
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from contextlib import AbstractContextManager
    from typing import Any

    from PyQt5.QtCore import pyqtSignal
    from PyQt5.QtWidgets import QWidget

    from ...main_widget import OpenAIChatToolWindow as _Window
    from ...session_client import SessionClient, SessionList
    from ..message_card import MessageCard

    def _window() -> _Window: ...

    class ConversationHost(QWidget):
        _ai_state = _window()._ai_state
        _batch_cards: list[list[MessageCard] | None]
        _batch_placeholders = _window()._batch_placeholders
        _bottom_card_container = _window()._bottom_card_container
        _bottom_input_container = _window()._bottom_input_container
        _bottom_input_layout = _window()._bottom_input_layout
        _bottom_toolbar_strip = _window()._bottom_toolbar_strip
        _card_manager = _window()._card_manager
        _command_card = _window()._command_card
        _composer_tray = _window()._composer_tray
        _ctx_usage_ready: pyqtSignal
        _ctx_usage_revision = _window()._ctx_usage_revision
        _current_agent = _window()._current_agent
        _current_assistant_card = _window()._current_assistant_card
        _current_assistant_round_index = _window()._current_assistant_round_index
        _current_model_name = _window()._current_model_name
        _current_project = _window()._current_project
        _current_provider_name = _window()._current_provider_name
        _current_session_id = _window()._current_session_id
        _current_workdir = _window()._current_workdir
        _deferred_send_pending = _window()._deferred_send_pending
        _deferred_send_ready: pyqtSignal
        _displayed_session_id = _window()._displayed_session_id
        _exclusive_ui_modes = _window()._exclusive_ui_modes
        _file_mention_card = _window()._file_mention_card
        _first_run_guide = _window()._first_run_guide
        _gen_thread_pool = _window()._gen_thread_pool
        _history_load_ready: pyqtSignal
        _history_window_limit = _window()._history_window_limit
        _incremental_visible_batch_count = _window()._incremental_visible_batch_count
        _initial_visible_batch_count = _window()._initial_visible_batch_count
        _injected_team_mails = _window()._injected_team_mails
        _input_card = _window()._input_card
        _input_card_wrapper = _window()._input_card_wrapper
        _input_glow_underlay = _window()._input_glow_underlay
        _interrupt_complete: pyqtSignal
        _is_destroyed = _window()._is_destroyed
        _is_loading_history_batches = _window()._is_loading_history_batches
        _is_streaming = _window()._is_streaming
        _is_temp_scope = _window()._is_temp_scope
        _kept_session_tabs = _window()._kept_session_tabs
        _last_layout_scan = _window()._last_layout_scan
        _loading_session = _window()._loading_session
        _max_rendered_cards = _window()._max_rendered_cards
        _message_batch: list[list[dict[str, Any]]]
        _model_btn_container = _window()._model_btn_container
        _model_btn_icon = _window()._model_btn_icon
        _model_btn_text = _window()._model_btn_text
        _model_selector_card = _window()._model_selector_card
        _model_selector_card_content = _window()._model_selector_card_content
        _models_dev_ready: pyqtSignal
        _partial_flush_interval_s = _window()._partial_flush_interval_s
        _pending_lazy_cards = _window()._pending_lazy_cards
        _pending_message_queue = _window()._pending_message_queue
        _permission_floating_widget = _window()._permission_floating_widget
        _project_branch_container = _window()._project_branch_container
        _project_label = _window()._project_label
        _project_tray = _window()._project_tray
        _question_floating_widget = _window()._question_floating_widget
        _reload_ctx_gen = _window()._reload_ctx_gen
        _reload_ctx_ready: pyqtSignal
        _resize_preview_active = _window()._resize_preview_active
        _scroll_bottom_timer = _window()._scroll_bottom_timer
        _scroll_sync_timer = _window()._scroll_sync_timer
        _session_card_cache = _window()._session_card_cache
        _share_card_content = _window()._share_card_content
        _suspend_auto_scroll = _window()._suspend_auto_scroll
        _team_fs_watcher = _window()._team_fs_watcher
        _team_watch_paths = _window()._team_watch_paths
        _title_bar = _window()._title_bar
        _tool_card_map = _window()._tool_card_map
        _tool_control_card = _window()._tool_control_card
        _tool_permission_controller = _window()._tool_permission_controller
        _toolbar_capsule = _window()._toolbar_capsule
        _undo_delete_card = _window()._undo_delete_card
        _user_intentionally_away_from_bottom = _window()._user_intentionally_away_from_bottom
        _user_scroll_input_until = _window()._user_scroll_input_until
        _valid_configs = _window()._valid_configs
        _virtual_scroll_buffer = _window()._virtual_scroll_buffer
        _virtual_scroll_timer = _window()._virtual_scroll_timer
        _welcome_card_cache = _window()._welcome_card_cache
        _welcome_footer = _window()._welcome_footer
        _welcome_layout_active = _window()._welcome_layout_active
        _window_id: str
        backend: SessionClient
        cfg = _window().cfg
        chat_container = _window().chat_container
        chat_layout = _window().chat_layout
        chat_scroll_area = _window().chat_scroll_area
        contextActionRequested: pyqtSignal
        createResponse: pyqtSignal
        current_model_btn = _window().current_model_btn
        effort_btn = _window().effort_btn
        get_title_bar = _Window.get_title_bar
        history_manager = _window().history_manager
        input_area = _window().input_area
        insertResponse: pyqtSignal
        node_preview = _window().node_preview
        session_manager: SessionList | None
        title_edit = _window().title_edit

        # AttachmentInputMixin
        _add_attachment = _Window._add_attachment
        _clear_attachments = _Window._clear_attachments
        _encode_image_attachments_to_multimodal = _Window._encode_image_attachments_to_multimodal
        _on_files_dropped = _Window._on_files_dropped
        _prepare_attachments = _Window._prepare_attachments
        _queued_attachments = _Window._queued_attachments
        _rebuild_attachment_chips = _Window._rebuild_attachment_chips
        _record_input_history = _Window._record_input_history
        _restore_inline_files = _Window._restore_inline_files
        _sync_input_draft_attachments = _Window._sync_input_draft_attachments

        # ConversationAppearanceMixin
        _execute_skill_toggle = _Window._execute_skill_toggle

        # HistoryFirstPaintMixin
        _begin_history_first_paint = _Window._begin_history_first_paint
        _cancel_history_first_paint = _Window._cancel_history_first_paint
        _capture_session_frame = _Window._capture_session_frame
        _history_first_paint_gate = _Window._history_first_paint_gate
        _history_first_paint_theme_changed = _Window._history_first_paint_theme_changed

        # HistoryNavigationMixin
        _align_chat_messages = _Window._align_chat_messages
        _ensure_question_card = _Window._ensure_question_card
        _expand_history_at = _Window._expand_history_at
        _forget_reading_offset = _Window._forget_reading_offset
        _history_lookahead = _Window._history_lookahead
        _is_jump_in_flight = _Window._is_jump_in_flight
        _load_history_to_index = _Window._load_history_to_index
        _materialize_placeholder_batches_for_rebuild = _Window._materialize_placeholder_batches_for_rebuild
        _on_message_card_height_changed = _Window._on_message_card_height_changed
        _on_message_group_toggle = _Window._on_message_group_toggle
        _prepare_history_drag_range = _Window._prepare_history_drag_range
        _release_viewport_hold = _Window._release_viewport_hold
        _remember_reading_offset = _Window._remember_reading_offset
        _restore_batch_ui = _Window._restore_batch_ui
        _scroll_to_batch_index = _Window._scroll_to_batch_index
        _update_history_questions_badge = _Window._update_history_questions_badge
        _update_node_preview = _Window._update_node_preview

        # HistorySessionMixin
        _add_chat_widget = _Window._add_chat_widget
        _append_assistant_message = _Window._append_assistant_message
        _append_user_message = _Window._append_user_message
        _auto_save_current_session = _Window._auto_save_current_session
        _commit_message_change = _Window._commit_message_change
        _contains_user_text = staticmethod(_Window._contains_user_text)
        _count_user_messages = staticmethod(_Window._count_user_messages)
        _create_new_session = _Window._create_new_session
        _display_current_session = _Window._display_current_session
        _drop_session_workspace_states = _Window._drop_session_workspace_states
        _ensure_team_session_start_hooks = _Window._ensure_team_session_start_hooks
        _finalize_local_session_mutation = _Window._finalize_local_session_mutation
        _find_user_round_index_for_card = _Window._find_user_round_index_for_card
        _find_user_round_index_from_session = _Window._find_user_round_index_from_session
        _get_current_user_round_index = _Window._get_current_user_round_index
        _invalidate_current_session_card_cache = _Window._invalidate_current_session_card_cache
        _on_clear_shortcut = _Window._on_clear_shortcut
        _persist_authority = _Window._persist_authority
        _persist_session_after_mutation = _Window._persist_session_after_mutation
        _persistable_session_metadata = staticmethod(_Window._persistable_session_metadata)
        _refresh_chat_tree = _Window._refresh_chat_tree
        _report_history_write_failure = _Window._report_history_write_failure
        _reset_after_chat_removal = _Window._reset_after_chat_removal
        _save_current_session_to_history = _Window._save_current_session_to_history
        _schedule_session_send = _Window._schedule_session_send
        _session_has_history_to_save = _Window._session_has_history_to_save
        _switch_to_session_by_id = _Window._switch_to_session_by_id
        _sync_team_markers_from_record = _Window._sync_team_markers_from_record
        _team_kwargs_for_session = _Window._team_kwargs_for_session
        _update_assistant_message = _Window._update_assistant_message

        # MessageActionsMixin
        _clear_undo_store_for_session_switch = _Window._clear_undo_store_for_session_switch
        _delete_message = _Window._delete_message
        _on_branch_from_card_requested = _Window._on_branch_from_card_requested
        _on_code_action = _Window._on_code_action
        _on_open_file_requested = _Window._on_open_file_requested
        _on_save_file_requested = _Window._on_save_file_requested
        _restore_input_after_undo = _Window._restore_input_after_undo
        _safe_instance_attr = staticmethod(_Window._safe_instance_attr)
        _undo_from_message = _Window._undo_from_message

        # MessageBatchMixin
        _advance_visible_batch_window = _Window._advance_visible_batch_window
        _build_user_prefix_cache = _Window._build_user_prefix_cache
        _clamp_visible_batch_window = _Window._clamp_visible_batch_window
        _clear_chat_area = _Window._clear_chat_area
        _estimate_batch_height = _Window._estimate_batch_height
        _expire_kept_session = _Window._expire_kept_session
        _fix_new_card_message_index = _Window._fix_new_card_message_index
        _get_or_create_welcome_card = _Window._get_or_create_welcome_card
        _get_user_round_index_for_batch_index = _Window._get_user_round_index_for_batch_index
        _is_widget_alive = _Window._is_widget_alive
        _keep_previous_session_tab = _Window._keep_previous_session_tab
        _load_message_batch = _Window._load_message_batch
        _on_reload_ctx_ready = _Window._on_reload_ctx_ready
        _park_or_cache_current_session_cards = _Window._park_or_cache_current_session_cards
        _prepare_round_removal = _Window._prepare_round_removal
        _prepend_history_batches = _Window._prepend_history_batches
        _qt_widget_alive = staticmethod(_Window._qt_widget_alive)
        _rebuild_batch_cards_from_layout = _Window._rebuild_batch_cards_from_layout
        _refresh_all_cards_round_index = _Window._refresh_all_cards_round_index
        _register_new_cards_into_batches = _Window._register_new_cards_into_batches
        _remove_placeholder_widget = _Window._remove_placeholder_widget
        _render_message_to_card = _Window._render_message_to_card
        _reset_search_on_session_leave = _Window._reset_search_on_session_leave
        _restore_cached_session_cards = _Window._restore_cached_session_cards
        _restore_kept_session = _Window._restore_kept_session
        _schedule_quota_recheck = _Window._schedule_quota_recheck
        _session_is_running = _Window._session_is_running
        _sync_batch_structures = _Window._sync_batch_structures
        _viewport_batch_range = _Window._viewport_batch_range

        # ModelSelectionMixin
        _apply_pending_agent_switch = _Window._apply_pending_agent_switch
        _context_usage_revision = staticmethod(_Window._context_usage_revision)
        _follow_session_meta_model = _Window._follow_session_meta_model
        _follow_session_model = _Window._follow_session_model
        _get_current_workdir = _Window._get_current_workdir
        _get_model_btn_text_style = _Window._get_model_btn_text_style
        _latest_reply_message = staticmethod(_Window._latest_reply_message)
        _load_agent_list = _Window._load_agent_list
        _load_model_configs = _Window._load_model_configs
        _load_model_selector_to_card = _Window._load_model_selector_to_card
        _model_belongs_to_provider = _Window._model_belongs_to_provider
        _on_agent_changed = _Window._on_agent_changed
        _on_footer_model_label_clicked = _Window._on_footer_model_label_clicked
        _refresh_context_usage_indicator = _Window._refresh_context_usage_indicator
        _refresh_provider_icon_pixmap = _Window._refresh_provider_icon_pixmap
        _reply_messages = _Window._reply_messages
        _resolve_model_config_by_query = _Window._resolve_model_config_by_query
        _resolve_service_provider = _Window._resolve_service_provider
        _round_model_snapshot = _Window._round_model_snapshot
        _schedule_live_context_usage = _Window._schedule_live_context_usage
        _select_new_session_model = _Window._select_new_session_model
        _show_missing_model_warning = _Window._show_missing_model_warning
        _stamp_final_reply_elapsed = _Window._stamp_final_reply_elapsed
        _stop_stream_for_actions = _Window._stop_stream_for_actions
        _toggle_model_selector_card = _Window._toggle_model_selector_card
        _update_balance_display = _Window._update_balance_display
        _update_model_selector_btn = _Window._update_model_selector_btn
        _update_settings_effort_btn = _Window._update_settings_effort_btn

        # OpenAIChatToolWindow
        _apply_bottom_input_stack_style = _Window._apply_bottom_input_stack_style
        _build_ui_context = _Window._build_ui_context
        _close_history_panel = _Window._close_history_panel
        _close_message_search = _Window._close_message_search
        _create_message_widget = _Window._create_message_widget
        _current_provider_def_name = _Window._current_provider_def_name
        _ensure_height_batch = _Window._ensure_height_batch
        _ensure_model_selector_card = _Window._ensure_model_selector_card
        _ensure_model_selector_card_content = _Window._ensure_model_selector_card_content
        _ensure_permission_approval_widget = _Window._ensure_permission_approval_widget
        _ensure_question_floating_widget = _Window._ensure_question_floating_widget
        _ensure_share_card = _Window._ensure_share_card
        _ensure_temp_page_workdir = _Window._ensure_temp_page_workdir
        _ensure_temp_workdir = _Window._ensure_temp_workdir
        _ensure_tool_control_card = _Window._ensure_tool_control_card
        _execute_command = _Window._execute_command
        _finalize_model_config = _Window._finalize_model_config
        _focus_input_if_active = _Window._focus_input_if_active
        _get_current_model_config = _Window._get_current_model_config
        _get_session_model_config = _Window._get_session_model_config
        _history_popup_card = _Window._history_popup_card
        _history_service = _Window._history_service
        _is_resize_cycle_active = _Window._is_resize_cycle_active
        _is_tab_active = _Window._is_tab_active
        _load_model_config_to_card = _Window._load_model_config_to_card
        _model_selector_visible = _Window._model_selector_visible
        _notify_history_data_changed = _Window._notify_history_data_changed
        _on_project_url_import_result = _Window._on_project_url_import_result
        _prepare_large_branch = _Window._prepare_large_branch
        _refresh_cache_stats = _Window._refresh_cache_stats
        _refresh_history_page_if_active = _Window._refresh_history_page_if_active
        _refresh_plugin_input_button_icons = _Window._refresh_plugin_input_button_icons
        _safe_timer_call = _Window._safe_timer_call
        _set_ai_state = _Window._set_ai_state
        _settings_popup = _Window._settings_popup
        _sync_single_card_width = _Window._sync_single_card_width
        _sync_team_member_runtime_status = _Window._sync_team_member_runtime_status
        handle_recommended_question = _Window.handle_recommended_question

        # ProjectMixin
        _apply_team_project = _Window._apply_team_project
        _apply_team_workdir = _Window._apply_team_workdir
        _get_current_worktree_path = _Window._get_current_worktree_path
        _on_project_selected = _Window._on_project_selected
        _push_workbench_updates = _Window._push_workbench_updates
        _refresh_project_branch_style = _Window._refresh_project_branch_style
        _display_project_workdir = _Window._display_project_workdir
        _resolve_project_workdir = _Window._resolve_project_workdir
        _sync_artifact_panel = _Window._sync_artifact_panel
        _sync_working_directory = _Window._sync_working_directory
        _update_branch = _Window._update_branch
        _worktree_service = staticmethod(_Window._worktree_service)

        # ReadingPositionMixin
        _restore_session_reading_position = _Window._restore_session_reading_position
        _save_session_reading_position = _Window._save_session_reading_position
        _saved_session_reading_position = _Window._saved_session_reading_position

        # ReplyMixin
        _apply_agent_command_permissions = _Window._apply_agent_command_permissions
        _apply_interrupted_messages_to_session = _Window._apply_interrupted_messages_to_session
        _clear_input_area = _Window._clear_input_area
        _clear_pending_message_queue = _Window._clear_pending_message_queue
        _discard_deferred_cards = _Window._discard_deferred_cards
        _find_latest_assistant_card = _Window._find_latest_assistant_card
        _input_draft_key = _Window._input_draft_key
        _notify_if_inactive = _Window._notify_if_inactive
        _on_content_received = _Window._on_content_received
        _on_reasoning_content_received = _Window._on_reasoning_content_received
        _on_send_clicked = _Window._on_send_clicked
        _on_stop_clicked = _Window._on_stop_clicked
        _on_stream_finished = _Window._on_stream_finished
        _on_stream_started = _Window._on_stream_started
        _pending_entries_for = _Window._pending_entries_for
        _refresh_queue_card = _Window._refresh_queue_card
        _remember_withdrawn_interject = _Window._remember_withdrawn_interject
        _remove_interject_ghost_card = _Window._remove_interject_ghost_card
        _restore_input_draft_for_session = _Window._restore_input_draft_for_session
        _restore_recovered_interjects = _Window._restore_recovered_interjects
        _toggle_send_stop = _Window._toggle_send_stop
        _withdraw_interject_to_input = _Window._withdraw_interject_to_input
        _withdraw_pending_card = _Window._withdraw_pending_card
        _worker_actually_busy = _Window._worker_actually_busy

        # ScrollFollowMixin
        _calibrate_scroll_on_reshow = _Window._calibrate_scroll_on_reshow
        _extend_jump_scroll_lock = _Window._extend_jump_scroll_lock
        _has_recent_user_scroll_input = _Window._has_recent_user_scroll_input
        _history_fast_input = _Window._history_fast_input
        _is_jump_scroll_locked = _Window._is_jump_scroll_locked
        _is_view_at_bottom = _Window._is_view_at_bottom
        _landed_bottom_value = _Window._landed_bottom_value
        _lock_scroll_after_jump = _Window._lock_scroll_after_jump
        _mark_user_scroll_input = _Window._mark_user_scroll_input

        def _programmatic_scroll(self) -> AbstractContextManager[None]: ...

        _reset_bottom_follow = _Window._reset_bottom_follow
        _restore_scroll_value = _Window._restore_scroll_value
        _schedule_bottom_snap = _Window._schedule_bottom_snap
        _scroll_diag = _Window._scroll_diag
        _scroll_to_bottom = _Window._scroll_to_bottom
        _should_follow_bottom = _Window._should_follow_bottom
        _sync_scroll_maximum = _Window._sync_scroll_maximum
        _unlock_scroll_after_jump = _Window._unlock_scroll_after_jump

        # SessionEventsMixin
        _bind_resumed_question = _Window._bind_resumed_question
        _dismiss_pending_overlay_cards = _Window._dismiss_pending_overlay_cards
        _hide_all_cards_for_question = _Window._hide_all_cards_for_question
        _merge_worker_messages = _Window._merge_worker_messages
        _on_error_retry_requested = _Window._on_error_retry_requested
        _persist_stream_piece = _Window._persist_stream_piece
        _publish_request_activity = _Window._publish_request_activity
        _publish_title_request = _Window._publish_title_request
        _resume_session_stream_ui = _Window._resume_session_stream_ui
        _studio_interruption = _Window._studio_interruption

        # TeamConversationMixin
        _check_and_process_pending = _Window._check_and_process_pending
        _clear_session_team_identity = _Window._clear_session_team_identity
        _ensure_team_watcher = _Window._ensure_team_watcher
        _execute_subagent_task = _Window._execute_subagent_task
        _finalize_injected_team_mails = _Window._finalize_injected_team_mails
        _forget_archived_team_members = _Window._forget_archived_team_members
        _get_session_display_title = _Window._get_session_display_title
        _get_team_manager = _Window._get_team_manager
        _handle_team_leave = _Window._handle_team_leave
        _on_task_stream_finished = _Window._on_task_stream_finished
        _on_team_restore_requested = _Window._on_team_restore_requested
        _on_team_session_terminal = _Window._on_team_session_terminal
        _persist_session_team_meta = _Window._persist_session_team_meta
        _publish_team_title = _Window._publish_team_title
        _rearm_team_watcher = _Window._rearm_team_watcher
        _refresh_team_ui = _Window._refresh_team_ui
        _resolve_model_selection_query = _Window._resolve_model_selection_query
        _spawn_team_members = _Window._spawn_team_members
        _start_team_watcher = _Window._start_team_watcher
        _store_window_model_for_session = _Window._store_window_model_for_session
        _sync_active_windows_to_team_manager = _Window._sync_active_windows_to_team_manager
        _sync_dialog_title = _Window._sync_dialog_title
        _sync_team_mail_on_stop = _Window._sync_team_mail_on_stop
        _team_model_for_profile = _Window._team_model_for_profile

        # WelcomeMixin
        _can_keep_project_home = _Window._can_keep_project_home
        _can_restore_native_home = _Window._can_restore_native_home
        _cancel_pending_welcome_render = _Window._cancel_pending_welcome_render
        _hide_first_run_guide = _Window._hide_first_run_guide
        _hide_welcome_cards = _Window._hide_welcome_cards
        _initial_welcome_mode = staticmethod(_Window._initial_welcome_mode)
        _invalidate_welcome_card = _Window._invalidate_welcome_card
        _promote_draft_tab = _Window._promote_draft_tab
        _remember_temp_session = _Window._remember_temp_session
        _rerender_welcome_card = _Window._rerender_welcome_card
        _schedule_initial_welcome = _Window._schedule_initial_welcome
        _set_welcome_layout = _Window._set_welcome_layout
        _show_initial_welcome = _Window._show_initial_welcome
        _sync_session_layout = _Window._sync_session_layout
        _update_first_run_progress = _Window._update_first_run_progress
        set_temp_scope = _Window.set_temp_scope
else:
    ConversationHost = object
