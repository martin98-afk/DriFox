"""把团队面板的操作绑定到对话视图。确认前后核对会话及团队，避免跨会话操作。"""

from loguru import logger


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

    def describe(expected_session_id):
        from ..dependencies import templates

        session, manager = current(expected_session_id)
        sid = session.session_id
        run = manager.get_member_run_id(sid) if manager.is_team_member(sid) else ""
        if not run:
            if manager.is_team_member(sid):
                raise ValueError("当前成员尚未关联团队，请用 /team --leave 离开。")
            return {
                "run_id": "",
                "has_draft": bool(host.input_area.toPlainText() or host._attachments),
                "templates": [
                    {"name": t["name"], "description": t.get("description", ""), "roles": list(t["agent_names"])}
                    for t in templates().list_templates()
                ],
            }

        members = {m["window_id"]: m["agent_name"] for m in manager.get_members(run_id=run)}
        failed = set(members).intersection(host._team_mail_errors)
        board = manager.get_team_tasks(sid, include_history=False)
        return {
            "run_id": run,
            "task_version": board["version"],
            "retry": sorted(failed),
            "members": members,
            "leader": manager.get_leader_window_id(run_id=run),
            "busy": [
                mid
                for mid in members
                if host._session_is_running(mid)
                or (mid not in failed and manager.get_member_busy_status(mid) == "busy")
                or mid in host._team_processing_sessions
                or (mid == sid and host._is_streaming)
            ],
            "unfinished": sum(item["status"] != "completed" for item in board["items"]),
        }

    def start(name, *, expected_session_id, roles, carry_draft=False):
        from ..dependencies import command_parser
        from ..widgets.ui_helpers import is_session_empty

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

    def leave(*, expected_session_id, run_id, members, leader, disband=False, task_version=None, retry=None):
        latest = describe(expected_session_id)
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
