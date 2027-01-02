"""团队成员菜单、批量入队与换轮。创建端口沿用团队恢复路径，保留界面当前模型选择。"""

from loguru import logger

from ..dependencies import agent_runtimes, teams


def member_options(current_sid, view_run):
    """菜单优先使用团队框指定的运行。模板与成员必须来自同一个运行。"""
    manager = teams()
    run = view_run
    if not run and current_sid:
        try:
            run = manager.get_member_run_id(current_sid)
        except Exception:
            run = ""
    run = run or manager.get_team_run_id()
    template = manager.get_template_for_run_id(run) or {}
    roles = [row["agent_name"] for row in template.get("agents") or [] if row.get("agent_name")]
    for member in manager.get_members(run_id=run or None):
        name = member.get("agent_name")
        if name and name not in roles:
            roles.append(name)
    return {"run_id": run, "roles": roles}


def _receipt(run_id, created):
    return {
        "status": "ok",
        "run_id": run_id,
        "count": len(created),
        "first": str(getattr(created[0], "session_id", "") or "") if created else "",
    }


def spawn(backend, create_member, agent_names, *, run_id, team_label, team_name, leader_agent, origin_session):
    """允许重复角色，仅首个匹配的角色担任队长。"""
    created = []
    runtime = agent_runtimes.team_choice(teams(), backend, run_id, origin_session) if origin_session else None
    leader_assigned = False
    leader_role = str(leader_agent or "leader").strip()
    for entry in agent_names or []:
        is_dict = isinstance(entry, dict)
        name = str(entry.get("agent_name", "") if is_dict else entry).strip()
        if not name:
            continue
        profile = str(entry.get("model_profile", "") if is_dict else "").strip().lower()
        is_leader = (not leader_assigned) and (name == leader_role)
        if is_leader:
            leader_assigned = True
        session = create_member(
            name,
            run_id=run_id,
            team_label=team_label,
            team_name=team_name,
            model_profile=profile,
            agent_runtime=runtime,
            is_leader=is_leader,
        )
        if session is not None:
            created.append(session)
    return _receipt(run_id, created)


def new_task(history, create_member, current_sid, view_run):
    """换轮以当前成员的真实归属优先。advance_run 核对原成员列表后才可离队。"""
    manager = teams()
    previous_run = ""
    try:
        if current_sid and manager.is_team_member(current_sid):
            previous_run = manager.get_member_run_id(current_sid) or ""
    except Exception:
        previous_run = ""
    if not previous_run:
        previous_run = view_run or ""
    if not previous_run:
        return {"status": "unbound"}
    members = manager.get_members(run_id=previous_run)
    if not members:
        return {"status": "empty"}

    old_ids = [m["window_id"] for m in members if m.get("window_id")]
    old_roles = []
    for m in members:
        mid = m.get("window_id")
        if not mid:
            continue
        model_sel = None
        runtime = ""
        try:
            rec = history.get_session_header(mid) if history else None
            md = (rec or {}).get("metadata") if isinstance(rec, dict) else None
            runtime = agent_runtimes.session_choice(md)
            if isinstance(md, dict) and isinstance(md.get("model"), dict):
                model_sel = md["model"]
        except Exception:  # noqa: BLE001
            model_sel = None
        old_roles.append(
            (str(m.get("agent_name") or "").strip(), str(m.get("model_profile") or "").strip(), model_sel, runtime)
        )
    team_label = ""
    try:
        team_label = (manager.get_template_for_run_id(previous_run) or {}).get("name") or ""
    except Exception:
        team_label = ""
    new_run_id = manager.advance_run(previous_run, old_ids)
    if not new_run_id:
        return {"status": "changed"}
    # 旧成员会话离队（旧会话记录/历史保留，仅解绑成员身份）
    for mid in old_ids:
        try:
            manager.leave_team(mid)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[_handle_team_new_task] 旧成员会话离队失败 {str(mid)[:8]}: {e}")
    created = []
    leader_assigned = False
    for role, profile, model_sel, runtime in old_roles:
        if not role:
            continue
        is_leader = (not leader_assigned) and role == "leader"
        if is_leader:
            leader_assigned = True
        session = create_member(
            role,
            run_id=new_run_id,
            team_label=team_label,
            model_profile=profile,
            model_selection=model_sel,
            agent_runtime=runtime,
            is_leader=is_leader,
        )
        if session is not None:
            created.append(session)
    if created and not leader_assigned:
        # 旧团队无 leader 角色成员（如全员 build/plan）：新团队不设 leader 会
        # 导致外部消息改投/leader 移交等全部退化，兜底首个新成员担任 leader。
        try:
            first_sid = str(getattr(created[0], "session_id", "") or "")
            if first_sid:
                manager.set_leader_window_id(first_sid)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[_handle_team_new_task] 兜底设置 leader 失败: {e}")
    return _receipt(new_run_id, created)
