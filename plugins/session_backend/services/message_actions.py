"""Authenticated UI round operations. Only the authoritative session resolves indices."""

from ..capabilities.chat_projection import _chat_text, message_version, visible_chat_rows
from ..core.conversation.message_content import _is_hook_message, get_user_round_ranges


def edit_round(backend, sid, action, index, version, *, owned_session=None, owner=None, personal=False):
    """Delete an ordinary round or truncate from it. Never roll back the file system."""
    action = {"delete_round": "delete", "rewind_round": "undo"}.get(action, action)
    if action not in ("delete", "undo") or type(index) is not int or index < 0 or not version:
        return {"ok": False, "error": "消息操作参数无效"}
    service = backend.bind_service()
    # 同一个会话调度锁阻止检查/写回之间的新请求入队。后台持久化有独立的待写判据。
    with service._lock:
        session = owned_session if owned_session is not None else backend.get_current_session(sid)
        state = service.snapshot(sid)
        if owned_session is not None:
            from ..core.conversation.owned_session import may_open
            authorized = bool(owner and session.session_id == sid and may_open(session.metadata, owner, personal=personal))
        else:
            authorized = bool(session and not session.metadata.get("background_owner"))
        if (
            not session or not authorized or not backend.owns_session(sid)
            or session.is_temp or session.metadata.get("team")
        ):
            return {"ok": False, "error": "此会话不支持远程历史修改"}
        if state.get("pending") or backend.session_removal_busy(sid):
            return {"ok": False, "error": "请等待该会话结束生成、排队和保存后再操作"}
        if version != message_version(session):
            return {"ok": False, "error": "消息已变化，请刷新后重试"}
        raw = list(session.messages)
        visible = visible_chat_rows(raw)
        if index >= len(visible):
            return {"ok": False, "error": "消息已不存在"}
        raw_index, selected = visible[index]
        # 插话、任务邮件、内部注入不是普通用户轮次，不能通过此入口删改。
        def special(m):
            return m.get("_hook_event") in ("TeamMail", "MobileSteer") or any(
                m.get(k) for k in ("_interject_pending", "_subagent_mail", "_team_mail")
            )

        if selected["role"] != "user" or _is_hook_message(selected) or special(selected):
            return {"ok": False, "error": "只能操作普通用户消息"}
        bounds = next(((lo, hi) for lo, hi in get_user_round_ranges(raw, consolidated=True)
                       if lo <= raw_index < hi), None)
        if not bounds:
            return {"ok": False, "error": "找不到对应用户轮次"}
        lo, hi = bounds
        if any(special(m) for m in raw[lo:(hi if action == "delete" else len(raw))]):
            return {"ok": False, "error": "所选范围包含团队来信或插话，请在桌面端处理"}
        if action == "undo" and (
            selected.get("_input_attachments") or selected.get("_image_attachments")
            or isinstance(selected.get("content"), list)
        ):
            return {"ok": False, "error": "含附件的消息请在桌面端撤销，以保留附件"}
        remaining = raw[:lo] + (raw[hi:] if action == "delete" else [])
        history = backend.history_manager
        if not history:
            return {"ok": False, "error": "历史存储不可用"}
        kwargs = dict(compaction_state={}, compaction_cache={}, last_api_prompt_tokens=0, last_api_message_count=0)
        if remaining:
            saved = history.update_session_by_id(sid, remaining, **kwargs)
        else:
            saved = history.save_cleared_session(sid, **kwargs)
        if not saved:
            return {"ok": False, "error": "未能保存历史，未修改消息"}
        session.set_messages(remaining, preserve_compaction=False)
        session._reset_prompt_usage()
        backend.reset_project_context_dedup(sid)
    service.publish(sid, "remote_history_changed", {"action": action})
    backend._publish_session_activity("history_changed", session)
    return {
        "ok": True, "message_version": message_version(session),
        "draft": str(selected.get("_raw_input_text", _chat_text(selected.get("content"))) or "") if action == "undo" else "",
    }
