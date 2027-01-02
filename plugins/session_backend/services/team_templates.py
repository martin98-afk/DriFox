"""Authoritative team template commands; frontends only display receipts."""

from ..dependencies import teams, template_types, templates


def template_action(backend, action, sid="", name="", *, confirmed_roles=None, model=None):
    directory = templates()
    if action == "choices":
        return sorted(
            ({"value": row["name"], "description": (row.get("description") or "").strip()}
             for row in directory.list_templates()),
            key=lambda row: row["value"],
        )
    if action == "list":
        rows = directory.list_templates()
        return {"rows": rows, "directory": str(directory.user_dir or "user-custom 插件")}
    if action == "delete":
        if directory.delete(name):
            return {"deleted": True}
        return {"deleted": False, "source": directory.get_source(name)}
    if action in ("preview", "load"):
        template = directory.load(name)
        roles = [{"agent_name": a.agent_name, "description": getattr(a, "description", "")} for a in template.agents]
        if backend.agent_manager is None:
            return {"ready": False, "roles": roles}
        available = [a.name for a in backend.agent_manager.list_agents(include_hidden=False)
                     if a.mode in ("subagent", "all")]
        missing = template.validate_agent_names(available)
        if action == "preview":
            return {"ready": True, "name": template.template_name, "description": template.description,
                    "roles": roles, "missing": missing}
        from .team_navigation import _current, create_run

        source = _current(backend, sid)
        if not roles or missing or [r["agent_name"] for r in roles] != list(confirmed_roles or ()):
            raise ValueError("团队成员已变更，请重新选择团队。")
        return create_run(backend, source, teams(), template, model, name=name)
    if action != "save":
        raise ValueError("未知团队模板操作")
    current = backend.get_current_session()
    if not sid or current is None or current.session_id != sid or backend._ui_session_id != sid or not backend.owns_session(sid):
        raise ValueError("对话已切换，请重新保存团队模板。")
    manager = teams()
    run = (manager.get_member_run_id(sid) or "") if manager.is_team_member(sid) else ""
    names = []
    active = 0
    if run:
        for member in manager.get_members(run_id=run) or []:
            agent = str(member.get("agent_name") or "").strip()
            if agent:
                active += 1
                if agent not in names:
                    names.append(agent)
    if not names:
        agent = str(backend._ui_agent or "").strip()
        if agent:
            names, active = [agent], 1
    if not names:
        return {"empty": True}
    descriptions = {}
    template = manager.get_template_for_run_id(run) if run else None
    for item in (template or {}).get("agents") or []:
        if isinstance(item, dict) and item.get("agent_name"):
            desc = str(item.get("description") or "").strip()
            if desc:
                descriptions[item["agent_name"]] = desc
    candidate = template_types.Template(
        schema_version=1,
        template_name=name,
        description=f"由 {active} 个活跃窗口保存（去重 {len(names)} 个角色）",
        agents=[template_types.TemplateAgent(agent_name=agent, description=descriptions.get(agent, ""))
                for agent in names],
    )
    return {"name": name, "roles": names, "path": str(directory.save(candidate))}
