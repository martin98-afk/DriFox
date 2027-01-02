"""DriFox 桌面独有的会话导航、标题、快捷键和状态展示。"""

from __future__ import annotations

from typing import Any

from loguru import logger

from ..dependencies import activity_feed, builtin_commands, engine_commands, info_bar_guard
from .. import window_registry as ui_windows
from . import ui_core
from .title_core import _session_title_commit


def _session_focus(host: Any):
    def focus(window_id: str = "", session_id: str = "", *, reopen: bool = False) -> bool:
        if not isinstance(session_id, str) or not session_id.strip() or (not window_id and not reopen):
            return False
        tm = ui_core._resolve_tab_window()
        if not window_id:
            # 只给出会话标识时按当前前端的历史导航处理，保留延后切换行为。
            current = tm.get_current_window() if tm else None
            if current is None or getattr(current, "_is_destroyed", False):
                return False
            current.handle_recommended_question(session_id, "session")
            return True
        win = ui_core._live_session(window_id, session_id)
        if win is None and reopen:
            from drifox_zero.application import service as _service

            for candidate in ui_windows.alive_window_instances():
                if ui_core._live_session(candidate._window_id, session_id):
                    win = candidate
                    break
            if win is None and tm and tm.get_current_window():
                history = _service("service.session_storage:history")()
                record = history.peek_session_record(session_id)
                if record is None:
                    record = history.get_session_by_session_id(session_id, cache_messages=False)
                if record:
                    win = tm.spawn_tab(tm.get_current_window(), session_record=record, project=record.get("project"))
        if win is None:
            return False
        # [单窗口] 唯一视图按会话绑定：旧逻辑按窗口索引激活会把活动条第一行绑成目标。
        activate = getattr(tm, "activate_session_window", None) if tm is not None else None
        if callable(activate):
            try:
                if activate(session_id) is True:
                    return ui_core._raise_main_window(win.window())
            except Exception as exc:  # noqa: BLE001 - 回退旧窗口索引路径
                logger.debug(f"[Capability] 激活会话失败 session={session_id}: {exc}")
        if tm and (index := tm._window_to_index.get(id(win), -1)) >= 0:
            tm._tab_panel.set_active_index(index)
            tm._show_conversation_view()
        return ui_core._raise_main_window(win.window())

    return focus


def _activity_ui_state(state: Any) -> str:
    """ActivityTable 状态 → 前端沿用的会话运行状态词表（idle 不收录）。"""
    return {
        "running": "streaming",
        "waiting_answer": "question",
        "error": "error",
    }.get(str(getattr(state, "value", state) or ""), "")


def _conversation_activity(host: Any, ctx: Any):
    """跨窗口对话活动通知栈，事件由主程序写入 UIEventBus 历史。"""
    EV_CONVERSATION_ACTIVITY = activity_feed.EV_CONVERSATION_ACTIVITY
    snapshot = activity_feed.snapshot
    bus = activity_feed.activity_bus

    def subscribe(callback):
        """订阅跨窗口对话活动；返回退订句柄（callable，truthy 兼容旧契约）。"""
        if not callable(callback):
            return False
        from drifox_zero.capabilities.providers._subscriptions import listen_bus

        return listen_bus(ctx, "conversation.activity", bus, EV_CONVERSATION_ACTIVITY, callback)

    def sessions():

        rows = []
        for win in ui_windows.alive_window_instances():
            if getattr(win, "_is_destroyed", False):
                continue
            session = win.session_manager.get_current_session()
            if session:
                rows.append(
                    {
                        "window_id": win._window_id,
                        "session_id": session.session_id,
                        "title": session.name,
                        "state": win._ai_state,
                        "initializing": bool(getattr(win, "_initialization_in_progress", False)),
                        "question_id": win._question_tool_call_id or "",
                        "permission_id": win.__dict__.get("_manual_permission_id") or "",
                    }
                )
        return rows

    def states():
        """活动表投影：session_id → 运行状态（含切走后仍在后台跑的会话）。"""
        from ..dependencies import session_activity

        out = {}
        try:
            rows = session_activity.list_active()
        except Exception:
            return out
        for row in rows:
            state = _activity_ui_state(row.state)
            if row.session_id and state:
                out[row.session_id] = state
        return out

    def subscribe_states(callback):
        """订阅活动表状态变化：后台会话开始/等待交互/报错/结束都会通知。

        返回退订句柄（callable，truthy 兼容旧契约）。
        """
        if not callable(callback):
            return False
        from ..dependencies import session_activity

        svc = session_activity

        from drifox_zero.capabilities.providers._subscriptions import listen

        def connect(deliver):
            def forward(session_id, row) -> None:
                payload = {
                    "session_id": str(session_id or ""),
                    "state": _activity_ui_state(row.state) if row is not None else "",
                }
                if not info_bar_guard.post_to_main(lambda: deliver(payload)):
                    try:
                        deliver(payload)
                    except Exception:
                        logger.exception("[Capability] 活动监听回调失败")

            svc.add_activity_listener(forward)
            return lambda: svc.remove_activity_listener(forward)

        return listen(ctx, "conversation.activity", callback, connect)

    return {
        "subscribe": subscribe,
        "snapshot": snapshot,
        "sessions": sessions,
        "states": states,
        "subscribe_states": subscribe_states,
    }


def _command_read(host: Any):
    """命令列表查询。"""

    def api() -> dict:
        from .. import ui_plugin_registry as ui_entries

        registry = ui_entries.UIPluginRegistry.get_instance()
        return {
            "all": engine_commands().get_all_commands,
            "ui_names": registry.get_ui_command_names,
            "ui_version": registry.get_ui_commands_version,
            "shortcuts": ui_entries.load_ui_command_shortcuts,
        }

    return api


def _command_reload(host: Any):
    """命令热重载（改命令文件后生效）。"""

    def api() -> dict:
        def reload_all() -> None:
            builtin_commands.reload_all_commands()

        from .. import ui_plugin_registry as ui_entries

        return {
            "reload": reload_all,
            "save_shortcut": ui_entries.save_ui_command_shortcut,
            "save_shortcuts": ui_entries.update_ui_command_shortcuts,
        }

    return api


def _model_set(host: Any):
    """model.set：设置当前窗口的服务商与模型（只改窗口实例态，不写全局默认）。

    解析复用宿主 ``_resolve_history_model_target``（config_id 直查 → provider
    反查 → 模型名唯一匹配；多匹配不明确返回 None），该函数是纯解析，复用安全。
    指定前台会话时标为手动选择，避免被延迟初始化覆盖；后台会话只写自己的元数据。
    旧式只指定窗口的调用不改变手动选择标记。
    流式中调用允许：本轮 worker 已持有 llm_config，下一轮生效。
    """

    def set_model(
        model: str = "", provider: str = "", config_id: str = "", window_id: str = "", *, session_id: str = "",
        effort_only: bool = False, effort: str | None = None,
    ) -> dict:
        target_host = host
        if session_id:
            target_host = ui_core._live_session(window_id, session_id)
            if target_host is None or not target_host.backend.owns_session(session_id):
                return {"ok": False, "error": "session_not_found"}
        elif str(window_id or "").strip():
            target_host = ui_core._resolve_window_by_id(str(window_id))
            if target_host is None:
                return {"ok": False, "error": "window_not_found", "detail": f"窗口不存在: {window_id}"}
        if effort_only:
            if not session_id or not window_id:
                return {"ok": False, "error": "会话已关闭，请重新选择"}
            from .. import session_effort

            session = target_host.backend.session_by_id(session_id)
            if session is None:
                return {"ok": False, "error": "会话已关闭，请重新选择"}
            # Read the base configuration again after resetting an override, not a stale merged copy.
            config = target_host._get_session_model_config(session_id)
            if effort is not None:
                error = session_effort.set_effort(session, config, config_id, model, effort)
                if error:
                    return {"ok": False, "error": error}
                if target_host.backend.get_current_session() is session:
                    target_host._session_dirty = True
                    target_host._update_settings_effort_btn()
                config = target_host._get_session_model_config(session_id)
            return {"ok": True, "effort": session_effort.describe(session, config)}
        resolver = getattr(target_host, "_resolve_history_model_target", None)
        if not callable(resolver):
            return {"ok": False, "error": "not_found", "detail": "宿主窗口不支持模型解析"}
        try:
            target = resolver(str(model or ""), str(provider or ""), str(config_id or ""))
        except Exception as e:  # noqa: BLE001 — 解析异常按 not_found 降级
            logger.warning(f"[Capability] model.set 解析失败: {e}")
            return {"ok": False, "error": "not_found", "detail": str(e)}
        if not target:
            return {"ok": False, "error": "not_found", "detail": "无法解析到唯一的供应商/模型组合"}
        resolved_cid, resolved_model = target
        if session_id:
            # 新调用方精确指定会话。后台会话只写自己的模型，不能改动前台的模型按钮。
            if config_id and resolved_cid != config_id:
                return {"ok": False, "error": "not_found"}
            info = target_host._valid_configs.get(resolved_cid) or {}
            selected = target_host.backend.set_session_model(
                session_id, resolved_cid, resolved_model, str(info.get("provider_name") or "")
            )
            if selected is None:
                return {"ok": False, "error": "session_not_found"}
            if not selected:
                return {"ok": True, "config_id": resolved_cid, "model": resolved_model}
            target_host._user_manually_selected_model = True
            target_host._session_dirty = True
        target_host._current_provider_name = resolved_cid
        target_host._current_model_name = resolved_model
        refresh_btn = getattr(target_host, "_update_model_selector_btn", None)
        if callable(refresh_btn):
            refresh_btn()
        refresh_ctx = getattr(target_host, "_refresh_context_usage_indicator", None)
        if callable(refresh_ctx):
            refresh_ctx()
        return {"ok": True, "config_id": resolved_cid, "model": resolved_model}

    return set_model


def _lifecycle(host, ctx):
    from .session_lifecycle import session_lifecycle

    return session_lifecycle(host, ctx)


def register(registry):
    registry.register("session.focus", _session_focus, surface="ui", owner="qt_frontend")
    registry.register("conversation.activity", _conversation_activity, surface="ui", owner="qt_frontend")
    registry.register("model.set", _model_set, surface="ui", owner="qt_frontend")
    registry.register("command.read", _command_read, surface="ui", owner="qt_frontend")
    registry.register("command.reload", _command_reload, surface="ui", owner="qt_frontend")
    registry.register("session.lifecycle", _lifecycle)
    registry.register("session.title.commit", _session_title_commit)
