"""把团队面板的操作绑定到对话视图。确认前后核对会话及团队，避免跨会话操作。"""

from loguru import logger
from types import SimpleNamespace
from weakref import ref


def team_controls(host):
    def current(expected_session_id):
        from ..dependencies import teams

        session = host.session_manager.get_current_session()
        if (
            not expected_session_id
            or getattr(session, "session_id", None) != expected_session_id
            or host._current_session_id != expected_session_id
            or host.window().get_current_window() is not host
        ):
            raise ValueError("对话已切换，请在当前对话重新打开团队。")
        return session, teams()

    def describe(expected_session_id, settled):
        def is_current():
            return (bool(expected_session_id) and host._current_session_id == expected_session_id
                    and not host.__dict__.get("_is_destroyed") and host.window().get_current_window() is host)

        if not is_current():
            raise ValueError("对话已切换，请在当前对话重新打开团队。")

        def ready(snapshot, error):
            if not is_current():
                settled(None, ValueError("对话已切换，请在当前对话重新打开团队。"))
            elif error is not None:
                settled(None, error)
            else:
                snapshot = {**snapshot, "has_draft": bool(host.input_area.toPlainText() or host._attachments)}
                if snapshot.get("run_id") and host.__dict__.get("_is_streaming") and expected_session_id not in snapshot["busy"]:
                    snapshot["busy"] = [*snapshot["busy"], expected_session_id]
                settled(snapshot, None)

        return host.backend.query_team_management(expected_session_id, ready)

    def _begin(expected_session_id):
        session = host.session_manager.get_current_session()
        if (session is None or session.session_id != expected_session_id
                or host._current_session_id != expected_session_id or host._is_streaming
                or host.__dict__.get("_history_activation_pending")
                or host.__dict__.get("_pending_history_load")):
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
        from ..dependencies import command_parser
        from ..widgets.ui_helpers import is_session_empty

        if settled is not None and callable(getattr(type(host.backend), "start_team_navigation", None)):
            if not roles or "leader" not in roles:
                raise ValueError("请选择包含队长的团队模板。")
            source = host.session_manager.get_current_session()
            key = host._input_draft_key(session=source)
            text, attachments = host.input_area.toPlainText(), list(host._attachments)
            refs = host.input_area.session_references(text) if carry_draft else []
            model = {}
            if target := host._team_member_model_selection():
                cid, selected = target
                model = {"config_id": cid, "model_name": selected,
                         "provider_name": (host._valid_configs.get(cid) or {}).get("provider_name", "")}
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
                host.backend.start_team_navigation(expected_session_id, name, list(roles), model, ready,
                                                   link_origin=not is_session_empty(source) and not source.is_temp)
            except Exception as error:
                ready(None, error)
            return None

        source, manager = current(expected_session_id)
        if manager.is_team_member(expected_session_id) or host._is_streaming:
            raise ValueError("当前会话正在工作或已经入队，请稍后重试。")
        if not roles or "leader" not in roles:
            raise ValueError("请选择包含队长的团队模板。")
        key = host._input_draft_key(session=source)
        text, attachments = host.input_area.toPlainText(), list(host._attachments)
        refs = host.input_area.session_references(text) if carry_draft else []
        try:
            result = host._handle_team_load(name, confirmed_roles=tuple(roles))
        except command_parser.CommandNeedDegrade as exc:
            raise ValueError("有成员暂不可用，请检查智能体或换一个模板。") from exc
        if not result:
            return False
        run, count = result
        target = manager.get_leader_window_id(run_id=run)
        shell = host.window()
        if count != len(roles) or not target or not shell._bind_session(target):
            # 只处理本次刚建的独立会话，不碰其他正在工作的团队。
            shell._on_team_close_requested(run)
            raise ValueError("无法进入完整的团队，已取消组建。")
        if not is_session_empty(source) and not getattr(source, "is_temp", False):
            manager.link_origin(run, expected_session_id, name)
        if carry_draft and (text or attachments):
            _move_draft(host, key, target, text, attachments, refs)
        shell._show_conversation_view()
        shell._sync_team_tray()
        host.input_area.setFocus()
        return True

    def leave(*, expected_session_id, run_id, members, leader, settled, disband=False, task_version=None, retry=None):
        if callable(getattr(type(host.backend), "leave_team_navigation", None)):
            source, state = _begin(expected_session_id)
            expected = {"run_id": run_id, "members": members, "leader": leader,
                        "task_version": task_version, "retry": retry}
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
                host.backend.leave_team_navigation(expected_session_id, expected, completed,
                                                   disband=disband, dirty=dirty, worktree_path=worktree)
            except Exception as error:
                completed(None, error)
            return None

        def ready(latest, error):
            if error is not None:
                settled(None, error)
                return
            try:
                result = apply_leave(latest, expected_session_id, run_id, members, leader, disband, task_version, retry)
            except Exception as exc:
                settled(None, exc)
            else:
                settled(result, None)

        return describe(expected_session_id, ready)

    def apply_leave(latest, expected_session_id, run_id, members, leader, disband, task_version, retry):
        if not run_id or latest["run_id"] != run_id or latest["members"] != members or latest["leader"] != leader:
            raise ValueError("团队成员已变化，请重新确认。")
        if expected_session_id in latest["busy"] or (disband and latest["busy"]):
            raise ValueError("仍有成员在处理任务。请先返回对话，待任务结束后再离开。")
        if disband and (
            (task_version is not None and latest["task_version"] != task_version)
            or (retry is not None and latest["retry"] != retry)
        ):
            raise ValueError("任务或待处理来信已变化，请重新确认。")
        _, manager = current(expected_session_id)
        shell = host.window()
        if disband:
            shell._on_team_close_requested(run_id)
        else:
            host._handle_team_leave(silent=True)
        # 仅验证原成员的离队结果；正常单人离队已可能绑定其他成员。
        if manager.is_team_member(expected_session_id) or (disband and manager.get_members(run_id=run_id)):
            raise ValueError("有成员尚未离开，请核对团队状态。")
        host.input_area.setFocus()
        return True

    def back(*, expected_session_id, run_id):
        _, manager = current(expected_session_id)
        if not run_id or manager.get_member_run_id(expected_session_id) != run_id:
            raise ValueError("团队已切换，请重新确认。")
        shell = host.window()
        origin = manager.origin_session(run_id)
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
