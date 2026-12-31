"""会话写入边界。消息、标题和归属分别提交，不接受对象字段补丁。"""

from copy import deepcopy


def rename(session, title, *, manual=False):
    if not isinstance(title, str) or not title.strip() or len(title) > 512 or type(manual) is not bool:
        raise ValueError("无效的会话标题")
    if not manual and session.user_edited_title:
        return False
    session.set_topic_summary(title.strip())
    if manual:
        session.set_user_edited_title(True)
    return True


def locate(session, project, *, workdir=None, worktree_path=None):
    if not isinstance(project, str) or not project.strip():
        raise ValueError("无效的项目")
    paths = {k: v for k, v in (("workdir", workdir), ("worktree_path", worktree_path)) if v is not None}
    if not all(isinstance(value, str) for value in paths.values()):
        raise ValueError("无效的项目目录")
    session.originating_project = project
    session.metadata.update(project=project, **paths)


def replace_messages(session, messages, *, preserve_compaction=False):
    if (
        type(preserve_compaction) is not bool
        or not isinstance(messages, list)
        or not all(isinstance(m, dict) for m in messages)
    ):
        raise ValueError("无效的会话消息")
    session.set_messages(deepcopy(messages), preserve_compaction=preserve_compaction)


def _splice(session, offset, tail, *, preserve_compaction=False):
    if type(offset) is not int or not 0 <= offset <= len(session.messages) or not isinstance(tail, list):
        raise ValueError("消息尾部越界")
    replace_messages(session, session.messages[:offset] + tail, preserve_compaction=preserve_compaction)


def _temporary(session, enabled):
    if type(enabled) is not bool:
        raise ValueError("临时会话需要布尔值")
    session.is_temp = enabled


def _branch(session, messages, title, project):
    from ..core.conversation.message_content import _is_hook_message

    if (
        any(not _is_hook_message(m) for m in session.messages)
        or not isinstance(title, str)
        or not isinstance(project, str)
        or not project.strip()
    ):
        raise ValueError("分支需要空会话、标题和项目")
    replace_messages(session, messages)
    session.name = session.topic_summary = title
    locate(session, project)


def _team(session, run_id, team_name="", agent=""):
    name = team_name
    if not all(isinstance(item, str) for item in (run_id, name, agent)):
        raise ValueError("无效的成员身份")
    if run_id:
        session.metadata["team"] = dict(run_id=run_id, name=name, agent=agent)
        if agent:
            session.metadata["agent"] = agent
    else:
        # 前端历史回写和权威会话已分离，离队必须在权威对象上保留原团队来信导航凭证。
        # 只取现有团队身份，不能由客户端提供历史 run_id 或在此恢复任何成员权限。
        from .team_history import _remember_team_link

        _remember_team_link(session.metadata)
        session.metadata.pop("team", None)
        session.metadata.pop("agent", None)


def _runtime(session, runtime_id):
    if not isinstance(runtime_id, str):
        raise ValueError("无效的运行时标识")
    from ..dependencies import agent_runtimes

    agent_runtimes.inherit(session.metadata, runtime_id, replace=True)


def _turn(session, *, skill=None, command=None, ephemeral=None, pin_on_first_save=None):
    if skill is not None and command is not None:
        raise ValueError("技能与命令不能同时提交")
    if pin_on_first_save is not None:
        if type(pin_on_first_save) is not bool:
            raise ValueError("草稿置顶需要布尔值")
        session.pin_on_first_save = pin_on_first_save
    if skill is not None or command is not None:
        session.metadata.pop("_pending_skill", None)
        session.metadata.pop("_pending_command", None)
    for key, value in (("_pending_skill", skill), ("_pending_command", command), ("_ephemeral_session", ephemeral)):
        if value is not None:
            session.metadata[key] = deepcopy(value)


_OPERATIONS = {
    "rename": rename,
    "location": locate,
    "temporary": _temporary,
    "branch": _branch,
    "replace_messages": replace_messages,
    "splice_messages": _splice,
    "turn": _turn,
    "runtime": _runtime,
    "team": _team,
}
MESSAGE_WRITES = {"branch", "replace_messages", "splice_messages"}


def edit(backend, sid, operation, **values):
    change = _OPERATIONS.get(operation)
    if change is None:
        raise ValueError("未知会话编辑操作")
    session = backend._session_by_id(sid)
    if session is None:
        raise LookupError("未接管该会话")
    if operation in MESSAGE_WRITES:
        runner = backend.session_runner(sid)
        if runner is not None and runner.busy:
            raise BlockingIOError("生成中不能替换消息")
    return change(session, **values)


def queue_interjection(backend, sid, message):
    """插话和本轮预写共用同一个 turn_id，撤回只处理本会话的待消费项。"""
    from ..core.conversation.backend import _put_hook_message, _take_stopped_inputs
    from ..core.conversation.interjection import InterjectionGate

    expected = message.get("_delivery_request_id")
    turn = message.get("_turn_id")
    if not sid or not expected or not turn:
        return False
    if not message.get("_interject_text") and not message.get("_interject_image_paths"):
        return False
    state = backend.session_snapshot(sid)
    pending = state.get("pending") or {}
    if not state.get("running") or state.get("request_id") != expected:
        return False
    if pending and pending.get("type") != "permission_requested":
        return False
    session = backend._session_by_id(sid)
    if not session:
        return False
    runner = backend.session_runner(sid)
    gate = getattr(runner, "interjections", None)

    def enqueue():
        if any(item.get("_turn_id") == turn for item in session.messages):
            return False
        session.add_user_message(
            deepcopy(message["content"]),
            _turn_id=turn,
            _interject_pending=True,
            _image_attachments=message.get("_interject_image_paths"),
            **{
                k: v
                for k, v in message.items()
                if k in ("_raw_input_text", "_input_attachments", "_session_refs", "_session_snapshots", "params")
            },
        )
        if _put_hook_message(backend._hook_message_queue, dict(message, _delivery_session_id=sid)):
            return True
        remove_pending(session, turn)
        return False

    def recover():
        # 工作线程只交还队列中尚未领取的消息，会话预写由领取草稿的线程撤销。
        recovered = _take_stopped_inputs(backend._hook_message_queue, sid, expected)
        if recovered:
            backend.stash_recovered_interjects(recovered)

    if not isinstance(gate, InterjectionGate) or not gate.submit(expected, enqueue, recover):
        return False
    persist_pending(backend, session)
    if pending and (cid := pending.get("call_id")):
        backend.decide_tool_permission(cid, "deny", reason="用户已插话，重新确认执行计划", session_id=sid)
    return True


def persist_pending(backend, session):
    history = getattr(backend, "_history_manager", None)
    if getattr(history, "writes_message_log", False) is True:
        backend._persist_runner_session(session)


def remove_pending(session, turn):
    if not session or not turn:
        return False
    kept = [m for m in session.messages if not (m.get("_turn_id") == turn and m.get("_interject_pending") is True)]
    if len(kept) != len(session.messages):
        session.set_messages(kept, preserve_compaction=False)
        return True
    return False


def interject(backend, sid, request_id, text, turn_id, *, withdraw=False):
    if withdraw:
        state = backend.session_snapshot(sid)
        if not request_id or not state.get("running") or state.get("request_id") != request_id:
            return False
        return bool(backend.withdraw_interject(text, turn_id=turn_id, session_id=sid, request_id=request_id))
    return queue_interjection(
        backend,
        sid,
        {
            "role": "user",
            "content": text,
            "_interject": True,
            "_delivery_request_id": request_id,
            "_interject_text": text,
            "_turn_id": turn_id,
        },
    )


def persist(backend, sid, *, project="", worktree_path="", team_members=None, pinned=False, mode="save"):
    """正文只取连接所持的权威会话，窗口仅提供工作区、置顶和成员展示信息。"""
    from . import history_edits

    session = backend._session_by_id(sid)
    if session is None or session is not backend.get_current_session():
        raise LookupError("不能保存已切走的会话")
    if mode == "metadata":
        if session.is_temp:
            return sid, False
        return sid, backend.history_manager.update_session_by_id(
            sid, session.messages, metadata=history_edits.metadata_for(session)
        )
    if mode not in ("save", "truncate", "restore"):
        raise ValueError("未知的保存操作")
    if session.is_temp or not session.messages:
        return sid, False
    history = backend.history_manager
    if mode == "restore":
        return history_edits.restore(history, session, sid, project, worktree_path)
    if mode == "truncate":
        return history_edits.save_or_archive_session(history, session, sid, project_fallback=project), False
    team = session.metadata.get("team") or {}
    fields = dict(
        compaction_state=session.compaction_state,
        compaction_cache=session.compaction_cache,
        system_prompt=session.system_prompt,
        worktree_path=worktree_path or "",
        metadata=history_edits.metadata_for(session),
        **history_edits.usage_for(session),
    )
    if team:
        fields.update(
            team_run_id=team["run_id"],
            team_name=team.get("name", ""),
            agent_name=team.get("agent", ""),
            team_members=team_members,
        )
    created = not history.update_session_by_id(sid, session.messages, **fields)
    if created:
        if not history.save_session(
            session.messages,
            session_id=sid,
            title=session.topic_summary or session.name,
            project=history_edits.project_for(history, sid, project, session),
            user_edited_title=session.user_edited_title,
            pinned=True if pinned else None,
            **fields,
        ):
            raise OSError("会话未能保存")
    elif pinned and not history.set_session_pinned(sid, True):
        raise OSError("未能置顶会话")
    return sid, created
