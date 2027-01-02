"""会话身份投影与团队交接。始终从当前成员表确定角色与队长。"""

from ..dependencies import teams, tools_team_members
from .team_history import clear_member, persist_member


def view(session, *, check_registry=False):
    identity = tools_team_members.session_team_meta(session) or {}
    sid = getattr(session, "session_id", "")
    return {
        "team": identity,
        "agent": tools_team_members.session_agent(session),
        "member": bool(identity or (check_registry and sid and teams().is_team_member(sid))),
    }


def restore_identity(session, sid, record, history=None):
    """兼容旧历史加载器，防止过期侧栏记录覆盖已离队或已换队的会话。"""
    run = str(record.get("team_run_id") or "").strip()
    agent = str(record.get("agent_name") or "").strip()
    name = str(record.get("team_name") or "").strip()
    actual = getattr(session, "session_id", None)
    if isinstance(actual, str) and actual and actual != sid:
        return {}
    if not run:
        if session is not None and (getattr(session, "metadata", None) or {}).get("team"):
            tools_team_members.set_session_team_meta(session, run_id="")
        return {}
    registered = False
    if sid and agent:
        manager = teams()
        member = _member(manager, sid)
        if member and member.get("run_id") and (
            member["run_id"] != run or member.get("agent_name") != agent
        ):
            return {}
        if history is None and not member:
            return {}
        if history is not None:
            header = history.peek_session_record(sid)
            if isinstance(header, dict):
                if header.get("session_id") != sid:
                    return {}
                name = str(header.get("team_name") or "").strip()
                if header.get("team_run_id") != run or header.get("agent_name") != agent:
                    return {}
            elif not member:
                return {}
        metadata = getattr(session, "metadata", None) or {}
        if isinstance(metadata, dict) and not member and run in (metadata.get("past_team_runs") or []):
            return {}
        if not member or member.get("agent_name") != agent:
            manager.join_team(window_id=sid, agent_name=agent, run_id=run, team_label=name)
            registered = True
        elif not member.get("run_id"):
            manager.update_member_team(sid, run, name)
    if session is not None:
        tools_team_members.set_session_team_meta(session, run_id=run, name=name, agent=agent)
    return {"run_id": run, "agent": agent, "name": name, "registered": registered}


def _member(manager, sid):
    return next((row for row in manager.get_members() if row.get("window_id") == sid), None)


def handoff_source(backend, sid):
    if not sid or not backend.owns_session(sid):
        return {}
    row = _member(teams(), sid)
    if not row or not row.get("run_id") or not row.get("agent_name"):
        return {}
    return {
        "source_sid": sid,
        "run_id": row["run_id"],
        "agent_name": row["agent_name"],
        "team_label": row.get("team_label") or "",
    }


def transfer(backend, sid, previous, *, persist=True):
    """只允许在同一宿主的两个会话间交接。旧视图不能指定队长或切换角色。"""
    old = previous.get("source_sid")
    if not sid or not old or sid == old or not backend.owns_session(sid) or not backend.owns_session(old):
        return False
    manager = teams()
    current = handoff_source(backend, old)
    if not current or current != previous or _member(manager, sid):
        return False
    target = backend._session_by_id(sid)
    source = backend._session_by_id(old)
    if source is None or target is None or tools_team_members.session_team_meta(target):
        return False
    if (getattr(target, "metadata", None) or {}).get("past_team_runs"):
        return False
    if backend.history_manager is not None:
        header = backend.history_manager.peek_session_record(sid)
        if isinstance(header, dict) and header.get("team_run_id"):
            return False
    run, role = current["run_id"], current["agent_name"]
    marker = tools_team_members.session_team_meta(source) or {}
    if marker and (marker.get("run_id") != run or marker.get("agent") != role):
        return False
    identity = _member(manager, old)
    if not identity or identity.get("run_id") != run or identity.get("agent_name") != role:
        return False
    meta = getattr(source, "metadata", None) or {}
    label = current["team_label"] or marker.get("name") or manager.get_team_label_by_run(run)
    profile = meta.get("team_model_profile") or identity.get("model_profile") or ""
    leader = manager.get_leader_window_id(run_id=run) == old
    manager.join_team(window_id=sid, agent_name=role, run_id=run, team_label=label, model_profile=profile)
    try:
        tools_team_members.set_session_team_meta(target, run_id=run, name=label, agent=role)
        selection = meta.get("model")
        if isinstance(selection, dict) and selection.get("model_name"):
            target.metadata["model"] = dict(selection)
        if profile:
            target.metadata["team_model_profile"] = profile
        if persist:
            persist_member(
                backend.history_manager, target, backend.current_project, run_id=run, team_name=label, agent_name=role
            )
        clear_member(backend.history_manager, old, source, backend.current_project, keep_empty=True)
    except Exception:
        manager.leave_team(sid)
        tools_team_members.set_session_team_meta(target, run_id="")
        raise
    manager.leave_team(old)
    if leader:
        manager.set_leader_window_id(sid)
    return True


def join(backend, sid, role):
    """手动入队只接受当前会话和角色。项目及工作树由服务端解析。"""
    from .team_navigation import _current

    session = _current(backend, sid)
    agents = backend.agent_manager
    if not agents:
        raise RuntimeError("智能体管理器未初始化")
    choices = [a.name for a in agents.list_agents(include_hidden=False) if a.mode in ("subagent", "all")]
    if role not in choices:
        raise ValueError(f"未找到: {role}\n可用: {', '.join(choices)}")
    manager = teams()
    project = str(backend.current_project or "").strip()
    if not project:
        raise ValueError("请先选择项目。")
    resources = backend.tool_resources
    directory = "" if session.is_temp or resources is None else str(resources.get_workdir() or "")
    run = manager.resolve_run_id_for_project(project, directory) or manager.get_team_run_id()
    if not run or manager.get_project_for_run_id(run) != project:
        raise ValueError("团队与当前项目不匹配。")
    active = _member(manager, sid) or {}
    identity = tools_team_members.session_team_meta(session) or {}
    if any(row.get("run_id") and row["run_id"] != run for row in (active, identity)):
        raise ValueError("当前会话已属于其他团队。")
    if not active and run in (session.metadata or {}).get("past_team_runs", []):
        raise ValueError("此会话已离队，请使用新会话加入。")
    name = (manager.get_template_for_run_id(run) or {}).get("name") or project
    label = manager.get_team_label_by_run(run)
    if not label or label == run:
        label = name
    workdir = manager.get_team_workdir(run)
    _current(backend, sid)
    manager.join_team(window_id=sid, agent_name=role, run_id=run, team_label=label)
    tools_team_members.set_session_team_meta(session, run_id=run, name=label, agent=role)
    persist_member(backend.history_manager, session, project, run_id=run, team_name=label, agent_name=role)
    return {"agent": role, "run_id": run, "name": name, "project": project, "workdir": workdir}
