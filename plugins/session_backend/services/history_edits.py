"""会话编辑与保存只依赖消息契约和历史存储。"""

from loguru import logger


def branch_selection(session, *, message_index=None, round_index=None, fallback_round=None):
    """轨迹按原始消息截断，页脚按完整轮次截断。只返回选中范围内配对完整的消息。"""
    from ..core.conversation import message_content as messages

    if not session or getattr(session, "is_temp", False) or (message_index is None) == (round_index is None):
        return None
    if message_index is not None:
        if not 0 <= message_index < len(session.messages):
            return None
        # 只规范化原始前缀。非法首条不能向后取到用户未选中的消息。
        rows = messages.consolidate_messages(session.messages[: message_index + 1])
        cutoff = len(rows)
    else:
        rows = messages.consolidate_messages(session.messages)
        ranges = messages.get_user_round_ranges(rows, consolidated=True)
        if not 0 <= round_index < len(ranges):
            round_index = fallback_round
        if round_index is None or not 0 <= round_index < len(ranges):
            return None
        cutoff = ranges[round_index][1]
    selected = messages.truncate_messages_at(rows, cutoff - 1)
    if not selected:
        return None
    if message_index is not None:
        # 轨迹分支调用方可以在创建窗口前继续处理原会话事件，冻结点击时的消息。
        from copy import deepcopy

        selected = deepcopy(selected)
    name = (session.name or "对话").replace(" [分支]", "")
    return {"messages": selected, "name": f"{name} [分支]", "round_index": round_index}


def _round_selection(session, round_index, expected=None):
    """只在同一份规范消息上计算并使用轮次边界。拒绝过期的调用方范围。"""
    from ..core.conversation import message_content as messages

    rows = messages.consolidate_messages(session.messages)
    ranges = messages.get_user_round_ranges(rows, consolidated=True)
    if not 0 <= round_index < len(ranges) or (expected is not None and ranges != expected):
        return None
    return rows, ranges[round_index]


def removed_messages(session, round_index, *, through_tail):
    selection = _round_selection(session, round_index)
    if selection is None:
        return None
    rows, (start, end) = selection
    return start, rows[start:] if through_tail else rows[start:end]


def truncate_messages_at_round(session, round_index: int, round_ranges=None) -> bool:
    selection = _round_selection(session, round_index, round_ranges)
    if selection is None:
        return False
    rows, (start, _) = selection
    session.set_messages(rows[:start], preserve_compaction=False)
    return True


def get_session_compaction_info(session) -> dict:
    """
    获取会话的压缩信息

    Args:
        session: ChatSession 对象

    Returns:
        dict 包含 compaction_state 和 compaction_cache
    """
    return {
        "compaction_state": getattr(session, "compaction_state", {}),
        "compaction_cache": getattr(session, "compaction_cache", {}),
    }


def save_or_archive_session(
    history_manager,
    session,
    current_session_id,
    compaction_info=None,
    project_fallback: str = None,
) -> str:
    """
    保存或归档会话

    Args:
        history_manager: 历史管理器
        session: ChatSession 对象
        current_session_id: 当前会话 ID
        compaction_info: 压缩信息字典
        project_fallback: 项目归属兜底值（当该会话首次落库且无任何已知归属时使用）；
            通常为 main_widget._current_project。**警告**：仅在已知会话从未保存过时
            才会被采用——对已有 SQLite 记录的会话，永远沿用其原有 project，避免
            "项目切换后老会话被错误划归新项目"或"被默认项目兜底覆盖"。

    Returns:
        新的会话 ID
    """
    if compaction_info is None:
        compaction_info = get_session_compaction_info(session)

    source_session_id = getattr(session, "session_id", None)
    target_session_id = source_session_id or current_session_id
    resolved_project = project_for(history_manager, target_session_id, project_fallback, session)

    # 🛡️ 会话 ID 以 session 本体为权威：current_session_id 只是调用方缓存，
    # 后台 finalize / 多标签页并发下可能滞后。旧实现优先用它定位记录，
    # 一旦两者不一致，A 会话的消息会被写进 B 会话（标题保留、内容串台）。
    if current_session_id and source_session_id and current_session_id != source_session_id:
        logger.warning(
            f"[SessionSave] session_id 不一致，以会话本体为准: cached={current_session_id[:8]} "
            f"session={source_session_id[:8]}"
        )

    save_kwargs = dict(compaction_info)
    if resolved_project is not None:
        save_kwargs["project"] = resolved_project
    if callable(getattr(session, "api_usage_dict", None)):
        save_kwargs.update(usage_for(session))
    if isinstance(getattr(session, "metadata", None), dict):
        save_kwargs["metadata"] = metadata_for(session)

    if target_session_id and history_manager.update_session_by_id(target_session_id, session.messages, **save_kwargs):
        return target_session_id
    if history_manager.save_session(session.messages, session_id=target_session_id or None, **save_kwargs) is False:
        raise OSError("截断后的会话未能保存")
    return target_session_id or getattr(session, "session_id", "") or ""


def truncate_and_remove_round(session, round_index, round_ranges, remove_cards_func=None) -> tuple:
    """
    截断并删除指定 round 的消息

    Args:
        session: ChatSession 对象
        round_index: round 索引
        round_ranges: round 范围列表（基于规范消息的索引）
        remove_cards_func: 删除卡片的函数

    Returns:
        (success, old_count, new_count)
    """
    selection = _round_selection(session, round_index, round_ranges)
    if selection is None:
        return False, 0, 0
    canonical, (start_idx, end_idx) = selection
    old_count = len(canonical)
    new_messages = canonical[:start_idx] + canonical[end_idx:]
    new_count = len(new_messages)

    session.set_messages(new_messages, preserve_compaction=False)

    return True, old_count, new_count


def project_for(history, session_id, current_project, session):
    # 1. 优先：会话级首发项目快照（用户在哪个项目下首发的对话）
    if session is not None:
        op = getattr(session, "originating_project", "") or ""
        if op:
            return op
    # 2. 次之：内存/SQLite 中该 session_id 的已有 project
    if not session_id or not history:
        return current_project
    try:
        existing = history.get_session_header(session_id)
        if existing:
            existing_project = existing.get("project")
            if existing_project:
                return existing_project
    except Exception as e:
        logger.warning(f"[ProjectResolve] 查询已有项目归属失败: {e}, fallback={current_project}")
    # 3. 兜底：current_project
    return current_project


def usage_for(session) -> dict[str, object]:
    if session is None:
        return {}
    getter = getattr(session, "api_usage_dict", None)
    if callable(getter):
        try:
            return dict(getter())
        except Exception:
            pass
    return {
        "last_api_prompt_tokens": getattr(session, "last_api_prompt_tokens", 0) or 0,
        "last_api_message_count": getattr(session, "last_api_message_count", 0) or 0,
        "last_api_prompt_from_usage": getattr(session, "last_api_prompt_from_usage", None),
        "token_calibration": getattr(session, "token_calibration", 0) or 0,
        "token_calibration_model": getattr(session, "token_calibration_model", "") or "",
    }


def metadata_for(session):
    meta = getattr(session, "metadata", None)
    if not isinstance(meta, dict):
        return {}
    return {k: v for k, v in meta.items() if isinstance(k, str) and not k.startswith("_")}


def restore(history, session, sid, project, worktree):
    target = getattr(session, "session_id", None) or sid
    fields = {
        **get_session_compaction_info(session),
        **usage_for(session),
        "worktree_path": worktree or "",
        "metadata": metadata_for(session),
    }
    created = not history.update_session_by_id(target, session.messages, **fields)
    if created and history.save_session(
        session.messages, session_id=target, project=project_for(history, target, project, session), **fields
    ) is False:
        raise OSError("恢复的会话未能保存")
    return target, created


def empty_session(session):
    from ..core.conversation.message_content import _is_hook_message

    return not session or not any(
        msg.get("role") in ("user", "assistant", "tool") and not _is_hook_message(msg)
        for msg in session.messages
    )


def settle_pinned_draft(history, session):
    if (
        getattr(session, "pin_on_first_save", False) is not True
        or getattr(session, "is_temp", False)
        or not session.messages
    ):
        return False
    header_reader = getattr(history, "get_session_header", None)
    if not callable(header_reader):
        return False
    try:
        header = header_reader(session.session_id, allow_full_read=False)
    except (OSError, RuntimeError, LookupError):
        # 写入失败或 worker 暂未就绪时保留意图，不能按收到 UI 事件猜测成功。
        return False
    if not header or header.get("session_id") != session.session_id or not header.get("message_count", 0):
        return False
    session.pin_on_first_save = False
    return True


def discard_empty(history, session):
    """空草稿只清理自己的旧记录，写入冲突留待下次保存时重试。"""
    if not session or not session.session_id or not empty_session(session):
        return False
    session._has_user_message_cached = False
    removed = session.is_temp or not history or history.delete_history_by_id(session.session_id, missing_ok=True)
    session._empty_history_cleanup_pending = not removed
    return bool(removed)


def save_decision(session):
    """Return a decision for the view. Only the owner of the view can discard the pending draft."""
    from ..core.conversation.message_content import counts_as_session_input

    if not session or getattr(session, "is_temp", False):
        return "skip"
    if getattr(session, "_has_user_message_cached", False) and session.messages:
        return "save"
    if any(
        isinstance(message, dict) and message.get("_hook_injected") is True and message.get("_delivery_id")
        for message in session.messages
    ):
        return "save"
    if empty_session(session):
        return "discard" if getattr(session, "_empty_history_cleanup_pending", False) else "skip"
    session._empty_history_cleanup_pending = False
    if any(map(counts_as_session_input, session.messages)):
        session._has_user_message_cached = True
        return "save"
    return "save" if (getattr(session, "metadata", None) or {}).get("_ephemeral_session") else "skip"


def temporary_rows(sessions):
    from ..dependencies import session_preview

    out = []
    seen = set()
    for session in sessions:
        if session is None or not getattr(session, "is_temp", False):
            continue
        sid = str(getattr(session, "session_id", "") or "")
        if not sid or sid in seen:
            continue
        seen.add(sid)
        try:
            if empty_session(session):
                continue
            messages = list(getattr(session, "messages", None) or [])
        except Exception:
            continue
        if not messages:
            continue
        title = str(getattr(session, "topic_summary", "") or getattr(session, "name", "") or "临时会话")
        out.append(
            {
                "session_id": sid,
                "title": title,
                "preview": str(session_preview.get_message_preview(messages) or ""),
                "last_time": str(getattr(session, "last_updated", "") or ""),
                "message_count": len(messages),
            }
        )
    out.sort(key=lambda item: item["last_time"], reverse=True)
    return out


def merge_metadata(session, session_record) -> None:
    """把历史记录里最新的 metadata 合并进会话对象（模型选择以记录为准）。

    runner 运行中 ``resolve_session_for_runner`` 返回旧会话对象，其 metadata
    可能落后于 DB（用户后来选的模型）；不合并则恢复/补 hook 落盘会用旧
    metadata 覆盖记录，表现为团队会话恢复后各成员模型选择丢失。
    """
    if session is None or not isinstance(session_record, dict):
        return
    db_meta = session_record.get("metadata")
    if not isinstance(db_meta, dict):
        return
    cur = getattr(session, "metadata", None)
    if not isinstance(cur, dict):
        cur = {}
        session.metadata = cur
    # 活动 runner 可能仍持有旧选择。历史中已移除覆盖时也要恢复为跟随全局。
    if cur is not db_meta:
        from ..dependencies import agent_runtimes

        agent_runtimes.inherit(cur, agent_runtimes.session_choice(db_meta), replace=True)
    for key, value in db_meta.items():
        if key == "model" and isinstance(value, dict) and str(value.get("model_name") or ""):
            cur["model"] = dict(value)
        elif key not in cur:
            cur[key] = value


def _fill_missing_providers(session, configs, preferred, lookup):
    """关窗时只扫增量，旧数据中同一模型只查一次，无法消歧则留空。"""

    messages = session.messages
    cursor = getattr(session, "_provider_backfill_upto", 0)
    resolved = {}
    for i in range(cursor if cursor <= len(messages) else 0, len(messages)):
        msg = messages[i]
        if msg.get("role") != "assistant" or msg.get("provider_name") or not (model := msg.get("model_name")):
            continue
        if not isinstance(model, str) or not configs:
            continue
        if model not in resolved:
            cid = preferred
            target = lookup(configs, model, preferred=cid)
            if target:
                key = target[0]
                info = configs[key]
                resolved[model] = info.get("display_name") or (key if key == cid else info.get("provider_name") or key)
            else:
                resolved[model] = None
        if display := resolved[model]:
            msg["provider_name"] = display
    session._provider_backfill_upto = len(messages)


def save_local(history, session, *, current_project, worktree, team, closing, providers=None):
    """Offline fallback only. The active session owns the ID, project, title and pin intent."""
    if getattr(session, "is_temp", False):
        return False
    sid = getattr(session, "session_id", None)
    if closing and providers:
        _fill_missing_providers(session, *providers)
    messages = session.messages if closing else list(session.messages)
    common = {
        "compaction_state": getattr(session, "compaction_state", {}),
        "compaction_cache": getattr(session, "compaction_cache", {}),
        "system_prompt": getattr(session, "system_prompt", "") or "",
        "metadata": metadata_for(session),
        "worktree_path": worktree or "",
        **team,
        **usage_for(session),
    }
    pin = not closing and getattr(session, "pin_on_first_save", False) is True
    if sid is not None and history.update_session_by_id(sid, messages, **common):
        # 标题生成可能先创建历史，仍要向同一条记录补写置顶位。
        if pin and not history.set_session_pinned(sid, True):
            raise OSError("新会话置顶失败")
    else:
        initial = {}
        edited = getattr(session, "user_edited_title", False)
        if not closing or edited:
            initial["title"] = getattr(session, "topic_summary", "") or ""
        if edited:
            initial["user_edited_title"] = True
        if pin:
            initial["pinned"] = True
        project = project_for(history, sid, current_project, session)
        if history.save_session(messages, session_id=sid, project=project, **initial, **common) is False:
            # 归档中或内容已释放，存储端会拒绝写入。保留脏标记与首次置顶请求。
            return False
    if pin:
        session.pin_on_first_save = False
    return True


def flush_history(history, session_id, *, asynchronous):
    if asynchronous:
        return history.flush_pending_async()
    history.flush()
    if session_id:
        index = history.find_index_by_session_id(session_id)
        if index is not None:
            return history.get_current_title(index)
    return None
