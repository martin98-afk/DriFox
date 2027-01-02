"""复用原团队及历史会话。只对冷团队使用存储层已过滤离队记录的快照。"""

from typing import Any

from loguru import logger


def _team_entry_target(members, leader, *, target_agent="", target_window_id="", exclude=""):
    """同一 run 的成员中选择视角：显式身份优先，随后现任队长，再取幸存成员。"""
    rows = [m for m in members if isinstance(m, dict) and m.get("window_id") and m["window_id"] != exclude]
    if target_window_id:
        for m in rows:
            if m["window_id"] == target_window_id:
                return str(m["window_id"])
    elif target_agent:
        for m in rows:
            if m.get("agent_name") == target_agent:
                return str(m["window_id"])
    if any(m["window_id"] == leader for m in rows):
        return str(leader)
    return str(rows[0]["window_id"]) if rows else ""


def successor(manager, run_id, leaving):
    if not run_id:
        return ""
    members = [m for m in manager.get_members(run_id=run_id) if m.get("run_id", run_id) == run_id]
    return _team_entry_target(members, manager.get_leader_window_id(run_id=run_id), exclude=leaving)


def restore(history, tm_mgr, register_owned, create_member, run_id, target_agent="", target_window_id=""):
    if not isinstance(run_id, str) or not run_id:
        return None
    # 活跃团队的登记表是权威身份。仅进入现有成员，不重复 join、
    # 重置代理队长/任务状态或从历史快照复活已经离队的成员。
    try:
        live_members = [
            m
            for m in tm_mgr.get_members(run_id=run_id)
            if isinstance(m, dict) and m.get("window_id") and m.get("run_id", run_id) == run_id
        ]
    except Exception as exc:
        logger.warning(f"[_on_team_restore_requested] 读取成员失败: {exc}")
        return
    # 即使已有一个活跃成员，旧版本启动时也可能误清理过其他成员。
    # 用轻量权威团队记录补齐缺失的既有会话，不从旧快照复活已离队成员，
    # 不重新 join 活跃成员，避免重置其任务/忙碌状态。
    member_sessions = []
    snapshot_members = []
    try:
        if live_members:
            member_sessions = history.get_team_sessions_by_run_id(run_id)
        else:
            projection = history.frontend_team_restore_snapshot(run_id)
            member_sessions = projection["members"]
            snapshot_members = projection["snapshots"]
    except Exception:
        member_sessions = []
    member_sessions = [row for row in member_sessions if row.get("team_run_id") == run_id]
    if live_members:
        live_ids = {str(m["window_id"]) for m in live_members}
        repaired = False
        for rec in member_sessions:
            sid = str(rec.get("session_id") or "")
            agent = str(rec.get("agent_name") or "")
            if not sid or not agent or sid in live_ids or rec.get("team_run_id") != run_id:
                continue
            try:
                owner = tm_mgr.get_member_run_id(sid)
                if tm_mgr.is_team_member(sid) or (owner and owner != run_id):
                    continue
                meta = rec.get("metadata")
                meta = meta if isinstance(meta, dict) else {}
                tm_mgr.join_team(
                    window_id=sid,
                    agent_name=agent,
                    run_id=run_id,
                    team_label=str(rec.get("team_name") or ""),
                    model_profile=str(rec.get("model_profile") or meta.get("team_model_profile") or ""),
                )
                repaired = True
                if register_owned is not None:
                    register_owned(rec)
            except Exception as exc:
                logger.warning(f"[_on_team_restore_requested] 补登记成员失败: {exc}")
        if repaired:
            live_members = tm_mgr.get_members(run_id=run_id)
        target_sid = _team_entry_target(
            live_members,
            tm_mgr.get_leader_window_id(run_id=run_id),
            target_agent=target_agent,
            target_window_id=target_window_id,
        )
        return {"active": True, "session_id": target_sid}

    if not member_sessions:
        return None

    team_label = next(
        (str(s.get("team_name") or "").strip() for s in member_sessions if str(s.get("team_name") or "").strip()),
        "",
    )
    if not team_label:
        try:
            team_label = str(tm_mgr.get_team_label_by_run(run_id) or "").strip()
        except Exception:  # noqa: BLE001
            team_label = ""
    team_label = team_label or "团队对话"

    # 2) 权威存储端已合并成员快照并排除离队记录。
    sessions_by_agent: dict[str, list[dict[str, Any]]] = {}
    for session in member_sessions:
        agent_name = str(session.get("agent_name") or "").strip()
        sid = str(session.get("session_id") or "").strip()
        if agent_name and sid:
            sessions_by_agent.setdefault(agent_name, []).append(session)
    for lst in sessions_by_agent.values():
        lst.sort(key=lambda s: str(s.get("last_time") or ""), reverse=True)

    # 3) 成员槽：有 window_id 的快照优先；同角色的无 window_id 模板/旧格式槽不再重复
    wid_agents = {str(r.get("agent_name") or "") for r in snapshot_members if r.get("window_id")}
    slots: list[dict[str, Any]] = []
    seen_slot_keys: set = set()
    for rec in snapshot_members:
        agent = str(rec.get("agent_name") or "").strip()
        old_wid = str(rec.get("window_id") or "").strip()
        if not agent:
            continue
        if old_wid:
            owner = tm_mgr.get_member_run_id(old_wid)
            if isinstance(owner, str) and owner and owner != run_id:
                continue
        if not old_wid and agent in wid_agents:
            continue
        key = (agent, old_wid)
        if key in seen_slot_keys:
            continue
        seen_slot_keys.add(key)
        slots.append(
            {
                "agent_name": agent,
                "old_window_id": old_wid,
                "model_profile": str(rec.get("model_profile") or ""),
                "session": None,
                "sid": "",
            }
        )
    if not slots:
        for agent in sessions_by_agent:
            slots.append(
                {
                    "agent_name": agent,
                    "old_window_id": "",
                    "model_profile": "",
                    "session": None,
                    "sid": "",
                }
            )

    # 4) 给槽匹配既有会话（不新建）：先精确匹配 old_window_id == session_id
    #    （会话化快照把成员 session_id 记在 window_id），再按同角色最新未用会话兜底。
    used_sids: set = set()
    for slot in slots:
        agent = slot["agent_name"]
        agent_sessions = sessions_by_agent.get(agent, [])
        matched = None
        old_wid = slot["old_window_id"]
        if old_wid:
            matched = next(
                (
                    s
                    for s in agent_sessions
                    if str(s.get("session_id") or "") == old_wid and str(s.get("session_id") or "") not in used_sids
                ),
                None,
            )
            if matched is None:
                # 旧数据：快照 window_id 是 win_xx，不映射会话 id → 取同角色最新未用会话
                matched = next(
                    (s for s in agent_sessions if str(s.get("session_id") or "") not in used_sids),
                    None,
                )
        else:
            matched = next(
                (s for s in agent_sessions if str(s.get("session_id") or "") not in used_sids),
                None,
            )
        if matched is not None:
            sid = str(matched.get("session_id") or "")
            slot["session"] = matched
            slot["sid"] = sid
            used_sids.add(sid)
            if not slot["model_profile"]:
                # 轻量会话记录无 model_profile 字段：从会话 metadata 的
                # team_model_profile 兜底（快照缺失时恢复成员档案）
                _md = matched.get("metadata") if isinstance(matched, dict) else None
                slot["model_profile"] = str(
                    matched.get("model_profile")
                    or (_md.get("team_model_profile") if isinstance(_md, dict) else "")
                    or ""
                )

    # 旧快照可能整个漏掉某角色（如 leader）：数据库里有会话的角色补槽
    for agent, agent_sessions in sessions_by_agent.items():
        if any(slot["agent_name"] == agent for slot in slots):
            continue
        cand = next(
            (s for s in agent_sessions if str(s.get("session_id") or "") not in used_sids),
            None,
        )
        if cand is None:
            continue
        sid = str(cand.get("session_id") or "")
        used_sids.add(sid)
        slots.append(
            {
                "agent_name": agent,
                "old_window_id": sid,
                "model_profile": "",
                "session": cand,
                "sid": sid,
            }
        )

    # 5) 重新登记团队成员：既有会话直接 join（成员 id = session_id）；
    #    仅快照里有、数据库无会话的成员才在原 run 下补建空成员会话。
    restored_infos: list[tuple] = []  # (sid, agent, old_wid, model_profile)
    for slot in slots:
        agent_name = slot["agent_name"]
        model_profile = slot["model_profile"]
        old_wid = slot["old_window_id"]
        sid = slot["sid"]
        if slot["session"] is not None and sid:
            owner = tm_mgr.get_member_run_id(sid)
            if isinstance(owner, str) and owner and owner != run_id:
                continue
            try:
                tm_mgr.join_team(
                    window_id=sid,
                    agent_name=agent_name,
                    run_id=run_id,
                    team_label=team_label,
                    model_profile=model_profile,
                )
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[_on_team_restore_requested] 登记成员 {agent_name} 失败: {e}")
                continue
            if register_owned is not None:
                try:
                    register_owned(slot["session"])
                except Exception:  # noqa: BLE001
                    pass
            restored_infos.append((sid, agent_name, old_wid, model_profile))
            continue
        # 快照成员无历史会话：在原 run 下补一个空成员会话（不产生新团队/新 run）
        try:
            new_sess = create_member(
                agent_name,
                run_id=run_id,
                team_label=team_label,
                model_profile=model_profile,
                is_leader=False,
            )
            if new_sess is None:
                continue
            new_sid = str(getattr(new_sess, "session_id", "") or "")
            if not new_sid:
                continue
            try:
                already_member = bool(tm_mgr.is_team_member(new_sid))
            except Exception:  # noqa: BLE001
                already_member = False
            if not already_member:
                try:
                    tm_mgr.join_team(
                        window_id=new_sid,
                        agent_name=agent_name,
                        run_id=run_id,
                        team_label=team_label,
                        model_profile=model_profile,
                    )
                except Exception:  # noqa: BLE001
                    pass
            if register_owned is not None:
                try:
                    register_owned(new_sess)
                except Exception:  # noqa: BLE001
                    pass
            restored_infos.append((new_sid, agent_name, old_wid, model_profile))
        except Exception as e:  # noqa: BLE001
            logger.error(f"[_on_team_restore_requested] 补建成员 {agent_name} 失败: {e}")

    if not restored_infos:
        return None

    # 6) 团队模板槽：老 run 的模板槽可能已被裁剪/无槽；缺失时按本 run 成员重建
    #    最小模板，避免 get_template_for_run_id 回退顶层残留模板（别的团队/为空）。
    try:
        existing_tpl = tm_mgr.get_template_for_run_id(run_id)
        tpl_name = str(existing_tpl.get("name") or "") if isinstance(existing_tpl, dict) else ""
        if not tpl_name or tpl_name != team_label:
            template_agents = []
            seen_agents: set = set()
            for _sid, agent_name, _wid, _profile in restored_infos:
                if agent_name in seen_agents:
                    continue
                seen_agents.add(agent_name)
                template_agents.append({"agent_name": agent_name, "description": ""})
            if template_agents:
                tm_mgr.set_template_for_run_id(
                    {
                        "name": team_label,
                        "description": "",
                        "agents": template_agents,
                        "runtime": True,
                    },
                    run_id,
                )
    except Exception as e:  # noqa: BLE001
        logger.debug(f"[_on_team_restore_requested] 补团队模板槽失败: {e}")

    # 7) leader：优先角色名 leader 的成员；否则保留现有合法 leader / 首个成员
    leader_sid = next((sid for sid, agent, _w, _p in restored_infos if agent == "leader"), "")
    if not leader_sid:
        try:
            cur_leader = str(tm_mgr.get_leader_window_id(run_id=run_id) or "")
        except Exception:  # noqa: BLE001
            cur_leader = ""
        if cur_leader and any(sid == cur_leader for sid, *_rest in restored_infos):
            leader_sid = cur_leader
    leader_sid = leader_sid or restored_infos[0][0]
    try:
        tm_mgr.set_leader_window_id(leader_sid)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[_on_team_restore_requested] 设置 leader 失败: {e}")

    # 8) 只重建本 run 的快照记录（保留其它团队快照，防多团队互相清空）
    try:
        tm_mgr.rebuild_team_members_snapshot(
            [
                (sid, agent_name, run_id, team_label, model_profile)
                for sid, agent_name, _wid, model_profile in restored_infos
            ],
            run_id=run_id,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[_on_team_restore_requested] 更新成员快照失败: {e}")

    enter_sid = leader_sid
    if target_agent:
        candidates = [info for info in restored_infos if info[1] == target_agent]
        if target_window_id:
            candidates = [info for info in candidates if info[2] == target_window_id]
        if candidates:
            enter_sid = candidates[0][0]
    return {
        "active": False,
        "session_id": enter_sid,
        "agent_name": next(agent for sid, agent, *_ in restored_infos if sid == enter_sid),
        "team_name": team_label,
        "count": len(restored_infos),
    }
