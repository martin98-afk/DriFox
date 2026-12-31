"""所有前端共用的团队成员会话创建过程。"""

import json

from loguru import logger

from ...dependencies import agent_runtimes, teams, tools_team_members


def create_team_member(
    backend,
    agent_name,
    *,
    run_id="",
    team_label="",
    model_profile="",
    model_selection=None,
    agent_runtime=None,
    is_leader=False,
    initial_messages=None,
    title="",
    project="",
    default_project="默认项目",
    trigger_hook=True,
    manager=None,
    history=None,
):
    if backend is None:
        return None
    tm = manager if manager is not None else teams()
    if history is None:
        history = getattr(backend, "history_manager", None)
    run_id = str(run_id or "") or tm.get_team_run_id()
    team_label = str(team_label or "").strip()
    if agent_runtime is None:
        agent_runtime = agent_runtimes.team_choice(tm, backend, run_id)
    project = project or (tm.get_project_for_run_id(run_id) if run_id else "") or default_project
    workdir = tm.get_team_workdir(run_id) if run_id else ""
    session = backend.create_detached_session()
    if session is None:
        return None
    sid = session.session_id
    try:
        tools_team_members.set_session_team_meta(session, run_id=run_id, name=team_label, agent=agent_name)
        meta = session.metadata
        agent_runtimes.inherit(meta, agent_runtime)
        if model_profile:
            meta["team_model_profile"] = str(model_profile)
        if isinstance(model_selection, dict) and model_selection.get("model_name"):
            meta["model"] = {
                key: str(model_selection.get(key) or "") for key in ("config_id", "model_name", "provider_name")
            }
        if workdir:
            meta["workdir"] = workdir
        session.originating_project = project
        if initial_messages:
            session.set_messages(list(initial_messages), preserve_compaction=True)
        if title:
            session.topic_summary = session.name = title
        tm.join_team(
            window_id=sid, agent_name=agent_name, run_id=run_id, team_label=team_label, model_profile=model_profile
        )
    except Exception:
        backend.forget_session(sid)
        raise
    if is_leader:
        tm.set_leader_window_id(sid)
    # Hook 注入团队上下文后再写历史，避免切回时丢失成员身份。
    if trigger_hook:
        try:
            backend.trigger_session_start_hook(session)
        except Exception:
            logger.exception("[team] 成员初始化 Hook 失败")
    if history is not None and not getattr(session, "is_temp", False):
        try:
            snapshot = json.dumps(tm.get_team_member_snapshot(run_id=run_id), ensure_ascii=False)
        except TypeError, ValueError:
            snapshot = ""
        try:
            history.save_session(
                list(session.messages or []),
                title=title or str(getattr(session, "topic_summary", "") or getattr(session, "name", "") or ""),
                session_id=sid,
                project=project,
                team_run_id=run_id,
                team_name=team_label,
                agent_name=agent_name,
                team_members=snapshot,
                metadata={k: v for k, v in session.metadata.items() if isinstance(k, str) and not k.startswith("_")},
                allow_empty=True,
            )
        except Exception:
            logger.exception("[team] 成员会话持久化失败 {}", sid)
    return session
