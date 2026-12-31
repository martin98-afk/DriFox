"""会话编辑与保存只依赖消息契约和历史存储。"""

from loguru import logger


def truncate_messages_at_round(session, round_index: int, round_ranges: list) -> bool:
    """
    截断会话消息到指定 round 之前

    Args:
        session: ChatSession 对象
        round_index: round 索引
        round_ranges: round 范围列表

    Returns:
        是否成功
    """
    if round_index < 0 or round_index >= len(round_ranges):
        return False

    cutoff_index = round_ranges[round_index][0]
    session.set_messages(session.messages[:cutoff_index], preserve_compaction=False)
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

    if target_session_id:
        if history_manager.update_session_by_id(target_session_id, session.messages, **save_kwargs):
            return target_session_id
        history_manager.save_session(session.messages, session_id=target_session_id, **save_kwargs)
        return target_session_id
    # 无任何可用 id（理论不可达）：交给 history_manager 生成新 id
    history_manager.save_session(session.messages, session_id=None, **save_kwargs)
    return getattr(session, "session_id", "") or ""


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
    if round_index < 0 or round_index >= len(round_ranges):
        return False, 0, 0

    from ..core.conversation import message_content as engine_messages

    start_idx, end_idx = round_ranges[round_index]
    canonical = engine_messages.consolidate_messages(session.messages)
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
    if created:
        history.save_session(
            session.messages, session_id=target, project=project_for(history, target, project, session), **fields
        )
    return target, created
