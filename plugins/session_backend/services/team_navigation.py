"""Ordered team mutations for the interactive desktop, with Worker-side revalidation."""

from .team_history import clear_member


def _current(backend, sid):
    session = backend.get_current_session()
    if not sid or session is None or session.session_id != sid or backend._ui_session_id != sid:
        raise ValueError("对话已切换，请重新确认团队操作。")
    if not backend.owns_session(sid) or backend._is_session_pinned(sid):
        raise ValueError("当前会话正在工作，请稍后重试。")
    return session


def _model_for(source, model):
    if isinstance(model, dict) and model.get("model_name") and model.get("config_id"):
        return {k: str(model.get(k) or "") for k in ("config_id", "model_name", "provider_name")}
    return (source.metadata or {}).get("model")


def start(backend, sid, name, roles, model, *, link_origin=False):
    from ..dependencies import teams, templates

    source = _current(backend, sid)
    manager = teams()
    if manager.is_team_member(sid):
        raise ValueError("当前会话已经入队。")
    template = templates().load(name)
    expected = [item.agent_name for item in template.agents]
    if not expected or "leader" not in expected or list(roles) != expected:
        raise ValueError("团队模板已变化，请重新选择。")
    available = {a.name for a in backend.agent_manager.list_agents(include_hidden=False) if a.mode in ("subagent", "all")}
    if template.validate_agent_names(available):
        raise ValueError("有成员暂不可用，请重新选择团队。")

    return create_run(backend, source, manager, template, model, name=name, link_origin=link_origin)


def create_run(backend, source, manager, template, model, *, name, link_origin=False):
    """只接收后端已验证的模板。命令入口允许历史无队长模板，面板仍要求队长。"""
    from ..dependencies import agent_runtimes
    from ..core.conversation.team_member import create_team_member

    sid = source.session_id
    expected = [item.agent_name for item in template.agents]
    run = manager.start_team_run(force=True)
    label = template.template_name or manager.get_team_label()
    created = []
    leader = ""
    try:
        manager.set_template_for_run_id({
            "name": template.template_name,
            "description": template.description,
            "agents": [{"agent_name": a.agent_name, "description": a.description} for a in template.agents],
        }, run_id=run)
        project = backend.current_project or "默认项目"
        manager.set_project_for_run_id(project, run)
        resources = backend.tool_resources
        workdir = "" if source.is_temp or resources is None else str(resources.get_workdir() or "")
        manager.set_team_workdir(workdir, run_id=run)
        runtime = agent_runtimes.team_choice(manager, backend, run, sid)
        selection = _model_for(source, model)
        for role in expected:
            is_leader = role == "leader" and not leader
            member = create_team_member(
                backend, role, run_id=run, team_label=label, agent_runtime=runtime,
                model_selection=selection, is_leader=is_leader, default_project=project,
            )
            if member is None:
                raise RuntimeError("无法创建完整团队")
            created.append(member)
            if is_leader:
                leader = member.session_id
        if "leader" in expected and (not leader or manager.get_leader_window_id(run_id=run) != leader):
            raise RuntimeError("团队队长未就绪")
        if link_origin and not source.is_temp and source.messages:
            manager.link_origin(run, sid, name)
        return {"run_id": run, "leader": leader, "count": len(created), "first": created[0].session_id}
    except Exception:
        # Only members from this newly allocated run can be rolled back. Historical
        # conversations are retained, just as for the existing close-team path.
        try:
            by_id = {member.session_id: member for member in created}
            for row in manager.get_members(run_id=run):
                mid = row["window_id"]
                clear_member(backend.history_manager, mid, by_id.get(mid) or backend._session_by_id(mid), backend.current_project)
                manager.leave_team(mid, save_now=False)
        finally:
            manager.flush_pending_saves()
        raise


def leave(backend, sid, expected, *, disband=False, dirty=False, worktree_path=""):
    from ..dependencies import base_settings, team_delivery, teams, templates
    from .session_actions import persist

    current = _current(backend, sid)
    manager = teams()
    latest = team_delivery.management_view(manager, backend._service_instance(), sid, backend.team_delivery_failures(), templates)
    run = expected.get("run_id")
    if not run or any(latest.get(key) != expected.get(key) for key in ("run_id", "members", "leader")):
        raise ValueError("团队成员已变化，请重新确认。")
    if sid in latest["busy"] or (disband and latest["busy"]):
        raise ValueError("仍有成员在处理任务，请稍后重试。")
    if disband and any(expected.get(k) is not None and latest[k] != expected[k] for k in ("task_version", "retry")):
        raise ValueError("任务或待处理来信已变化，请重新确认。")
    history = backend.history_manager
    if dirty and not current.is_temp and current.messages:
        header = history.get_session_header(sid) or {}
        worktree = worktree_path or current.metadata.get("worktree_path") or header.get("worktree_path") or ""
        persist(backend, sid, project=backend.current_project, worktree_path=worktree)
    history.flush()
    targets = list(latest["members"]) if disband else [sid]
    try:
        for mid in targets:
            if manager.get_member_run_id(mid) != run:
                raise ValueError("成员身份已变化")
            local = backend._session_by_id(mid)
            clear_member(history, mid, local, backend.current_project)
            manager.leave_team(mid, save_now=False)
    finally:
        manager.flush_pending_saves()
        history.flush()

    controller = backend.tool_permission_controller
    if controller is not None:
        controller.restore_user()
    agent = base_settings().llm_primary_agent.value or "build"
    if not backend.get_agent(agent) and (agents := backend.get_primary_agents()):
        agent = agents[0].name
    if backend._ui_agent != agent:
        backend.switch_agent(agent)
    backend.set_current_agent(agent)
    members = manager.get_members(run_id=run)
    from .team_restore import successor

    remaining = [m["window_id"] for m in members if m.get("window_id") != sid]
    return {
        "agent": agent,
        "members": remaining,
        "target": successor(manager, run, sid),
        "left": targets,
    }
