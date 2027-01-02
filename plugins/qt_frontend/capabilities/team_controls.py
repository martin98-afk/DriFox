"""把团队面板的操作绑定到对话视图。确认前后核对会话及团队，避免跨会话操作。"""

from types import SimpleNamespace
from weakref import ref

from loguru import logger


def team_controls(host):
    def current(expected_session_id):
        session = host.session_manager.get_current_session()
        if (
            not expected_session_id
            or getattr(session, "session_id", None) != expected_session_id
            or host._current_session_id != expected_session_id
            or host.window().get_current_window() is not host
        ):
            raise ValueError("对话已切换，请在当前对话重新打开团队。")
        return session

    def describe(expected_session_id, settled):
        def is_current():
            return (
                bool(expected_session_id)
                and host._current_session_id == expected_session_id
                and not host.__dict__.get("_is_destroyed")
                and host.window().get_current_window() is host
            )

        if not is_current():
            raise ValueError("对话已切换，请在当前对话重新打开团队。")

        def ready(snapshot, error):
            if not is_current():
                settled(None, ValueError("对话已切换，请在当前对话重新打开团队。"))
            elif error is not None:
                settled(None, error)
            else:
                snapshot = {**snapshot, "has_draft": bool(host.input_area.toPlainText() or host._attachments)}
                if (
                    snapshot.get("run_id")
                    and host.__dict__.get("_is_streaming")
                    and expected_session_id not in snapshot["busy"]
                ):
                    snapshot["busy"] = [*snapshot["busy"], expected_session_id]
                settled(snapshot, None)

        return host.backend.query_team_management(expected_session_id, ready)

    def _begin(expected_session_id):
        session = current(expected_session_id)
        if (
            host._is_streaming
            or host.__dict__.get("_history_activation_pending")
            or host.__dict__.get("_pending_history_load")
        ):
            raise ValueError("会话正在切换或工作，请稍后重试。")
        state = {"previous": session, "request": SimpleNamespace(session_id=None), "next": None}
        host._history_activation_pending = state
        return session, state

    def _finish(state):
        from PyQt5 import sip
        from PyQt5.QtCore import QTimer

        if sip.isdeleted(host) or host.__dict__.get("_is_destroyed"):
            return False
        if host.__dict__.get("_history_activation_pending") is not state:
            return False
        host._history_activation_pending = None
        if action := state["next"]:
            QTimer.singleShot(0, action)
            return False
        return True

    def start(name, *, expected_session_id, roles, carry_draft=False, settled=None):
        from ..widgets.ui_helpers import is_session_empty

        source = current(expected_session_id)
        key = host._input_draft_key(session=source)
        text, attachments = host.input_area.toPlainText(), list(host._attachments)
        refs = host.input_area.session_references(text) if carry_draft else []
        model = {}
        if target := host._team_member_model_selection():
            cid, selected = target
            model = {
                "config_id": cid,
                "model_name": selected,
                "provider_name": (host._valid_configs.get(cid) or {}).get("provider_name", ""),
            }
        source, state = _begin(expected_session_id)
        owner = ref(host)

        def ready(receipt, error):
            live = owner()
            active = _finish(state)
            if error is not None or not receipt:
                settled(None, error or ValueError("无法创建完整团队"))
                return
            if not active or live is None or live._current_session_id != expected_session_id:
                # The confirmed team exists, but a newer navigation owns the view.
                settled(True, None)
                return
            target = receipt["leader"]
            shell = live.window()

            def bound():
                if live._current_session_id == target:
                    if carry_draft and (text or attachments):
                        _move_draft(live, key, target, text, attachments, refs)
                    shell._show_conversation_view()
                    live.input_area.setFocus()
                settled(True, None)

            shell._request_history_activation(target, member=True, after_bind=bound)

        try:
            result = host.backend.start_team_navigation(
                expected_session_id,
                name,
                list(roles),
                model,
                ready if settled is not None else None,
                link_origin=not is_session_empty(source) and not source.is_temp,
            )
        except Exception as error:
            if settled is None:
                _finish(state)
                raise
            ready(None, error)
            return None
        if settled is None:
            # 旧插件的同步调用同样由 Worker 校验并提交。
            if not _finish(state) or not result or host._current_session_id != expected_session_id:
                return False
            target = result["leader"]
            shell = host.window()
            if not shell._bind_session(target):
                return False
            if carry_draft and (text or attachments):
                _move_draft(host, key, target, text, attachments, refs)
            shell._show_conversation_view()
            shell._sync_team_tray()
            host.input_area.setFocus()
            return True
        return None

    def leave(*, expected_session_id, run_id, members, leader, settled, disband=False, task_version=None, retry=None):
        source, state = _begin(expected_session_id)
        expected = {
            "run_id": run_id,
            "members": members,
            "leader": leader,
            "task_version": task_version,
            "retry": retry,
        }
        worktree = host.__dict__.get("_last_known_worktree") or ""
        # The Worker flushes the authoritative snapshot before clearing membership.
        dirty = bool(host.__dict__.get("_session_dirty"))
        owner = ref(host)

        def completed(receipt, error):
            live = owner()
            active = _finish(state)
            if error is not None or not receipt:
                settled(None, error or ValueError("团队离开失败"))
                return
            if live is None or live.__dict__.get("_is_destroyed"):
                return
            if live._current_session_id == expected_session_id:
                for mid in receipt["left"]:
                    live.__dict__.get("_team_mail_errors", set()).discard(mid)
                live._session_dirty = False
                live._restore_normal_session_context(projected_agent=receipt["agent"])
                session = live.session_manager.get_current_session()
                if session is not None:
                    live.title_edit.setText(live._get_session_display_title(session))
                    live._sync_dialog_title()
                live._update_model_selector_btn()
                live._notify_history_data_changed()
                target = receipt["target"]
                if active and target and not disband:
                    live.window()._request_history_activation(target, member=True)
                elif active:
                    live.input_area.setFocus()
            settled(True, None)

        try:
            host.backend.leave_team_navigation(
                expected_session_id, expected, completed, disband=disband, dirty=dirty, worktree_path=worktree
            )
        except Exception as error:
            completed(None, error)
        return None

    def back(*, expected_session_id, run_id):
        from ..dependencies import history_edits

        current(expected_session_id)
        shell = host.window()
        origin = history_edits("team_origin", expected_session_id, run_id)
        if not origin or not shell._bind_session(origin):
            shell.enter_new_chat()
        shell._show_conversation_view()
        return True

    return {"describe": describe, "start": start, "leave": leave, "back": back}


def _move_draft(host, source, target, text, attachments, refs):
    """进入新建的队长会话后才移交草稿，目标恢复失败仍保留来源。"""
    drafts, files = host._input_draft_texts, host._input_draft_attachments
    links = host.__dict__.setdefault("_input_draft_refs", {})
    if text:
        drafts[target] = text
    if refs:
        links[target] = refs
    if attachments:
        files[target] = attachments
    host._restore_input_draft_for_session(target)
    if (
        host.input_area.toPlainText() != text
        or list(host._attachments) != attachments
        or host.input_area.session_references(text) != refs
    ):
        logger.warning("[team] 草稿未完整恢复，已保留原会话草稿")
        return
    # 组建期间若源草稿已变，保留整份新草稿，不分开删除文字和附件。
    if drafts.get(source, "") == text and files.get(source, []) == attachments and links.get(source, []) == refs:
        drafts.pop(source, None)
        files.pop(source, None)
        links.pop(source, None)
