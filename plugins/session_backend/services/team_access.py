"""团队导航只使用权威成员记录。跨团队来信必须匹配完整路由。"""


def mail_target(session, history, session_id, *, label, run_id, expected_session_id, mail_id):
    from ..dependencies import teams, tools_team_members

    if not all(isinstance(value, str) for value in (session_id, label, run_id, expected_session_id, mail_id)):
        return False
    current = getattr(session, "session_id", "")
    if not current or (expected_session_id and expected_session_id != current):
        return False
    manager = teams()
    active = manager.get_member_run_id(current)
    team = tools_team_members.session_team_meta(session).get("run_id") or active
    if active and active != team:
        return False
    if (not session_id and "@" not in label) or session_id == current:
        return False

    def verified_letter():
        # 旧标签只允许在同一活动团队内唯一匹配。离队或跨团队需要原信和双方的完整身份。
        if not mail_id or not run_id or not session_id or current != expected_session_id:
            return False
        former = (getattr(session, "metadata", None) or {}).get("past_team_runs")
        for msg in reversed(getattr(session, "messages", ()) or ()):
            if not isinstance(msg, dict) or msg.get("role") != "user" or msg.get("_hook_event") != "TeamMail":
                continue
            route = msg.get("_team_mail")
            if not isinstance(route, dict) or route.get("id") != mail_id:
                continue
            recipient = route.get("to_run_id")
            if (
                route.get("from_window") == session_id
                and route.get("from_run_id") == run_id
                and route.get("from_agent")
                and route["from_agent"] != "user"
                and route.get("to_window") == current
                and recipient
                and (recipient == team if team else isinstance(former, list) and recipient in former)
            ):
                return True
        return False

    if not team or (run_id and run_id != team):
        if not verified_letter():
            return False
        team = run_id

    def candidates():
        for member in manager.get_members(run_id=team) or ():
            if (member.get("run_id") or team) == team:
                yield member
        # 重启后还未绑定的成员可能只在会话历史中。只读元数据，不解压消息。
        for record in history.get_team_sessions_by_run_id(team) or ():
            if record.get("team_run_id") == team:
                yield {"window_id": record.get("session_id"), "agent_name": record.get("agent_name")}

    matches = set()
    for member in candidates():
        sid = member.get("window_id")
        if not sid or sid == current:
            continue
        if session_id:
            if sid == session_id:
                matches.add(sid)
                break
        elif tools_team_members.member_ident_matches(member, label):
            matches.add(sid)
    if not matches and session_id and verified_letter():
        # 优先正常成员跳转。只在发件人已离队且记录仍可见时打开原始普通会话。
        record = history.peek_session_record(session_id)
        if not isinstance(record, dict) or record.get("session_id") != session_id or record.get("team_run_id"):
            return False
        metadata = record.get("metadata") or {}
        previous = metadata.get("past_team_runs")
        if metadata.get("team") or not isinstance(previous, list) or run_id not in previous:
            return False
        if manager.get_member_run_id(session_id):
            return False
        return record
    # 旧标识的四位后缀可能重合。绝不能用同名的新会话代替缺失的会话。
    if len(matches) != 1:
        return False
    target = matches.pop()
    bound = manager.get_member_run_id(target)
    if bound and bound != team:
        return False
    return {"session_id": target, "team_run_id": team}


def history_target(history, member):
    """侧栏只提交定位信息，不能提供可直接加载的会话内容。"""
    from ..dependencies import teams

    sid = member.get("session_id")
    run = member.get("team_run_id")
    if not isinstance(run, str) or not run:
        return None
    if not sid:
        agent, wid = member.get("agent_name"), member.get("window_id")
        if wid and (owner := teams().get_member_run_id(wid)) and owner != run:
            return None
        for slot in history.frontend_team_restore_snapshot(run)["snapshots"]:
            if agent and slot.get("agent_name") == agent and (slot.get("window_id") or "") == (wid or ""):
                return {"team_run_id": run, "agent_name": agent, "window_id": wid}
        return None
    if not isinstance(sid, str):
        return None
    active = teams().get_member_run_id(sid)
    if active and active != run:
        return None
    for row in history.get_team_sessions_by_run_id(run) or ():
        if row.get("session_id") == sid and row.get("team_run_id") == run:
            return row
    return None


def origin(sid, run):
    from ..dependencies import teams

    manager = teams()
    if not run or manager.get_member_run_id(sid) != run:
        raise ValueError("团队已切换，请重新确认。")
    target = manager.origin_session(run)
    return target if target and not manager.get_member_run_id(target) else ""
