"""团队成员离队、持久化和邮件回执判定，供任意前端使用。"""

from loguru import logger

from ..core.conversation import message_content
from ..core.conversation.chat_session import is_default_title
from ..dependencies import teams, tools_team_members
from .history_edits import metadata_for


def _remember_team_link(metadata, run_id=""):
    """仅供历史来信验证，不能据此恢复成员、权限或团队状态。"""
    if not isinstance(metadata, dict):
        return
    team = metadata.get("team")
    run = team.get("run_id") if isinstance(team, dict) else run_id
    if isinstance(run, str) and run:
        previous = metadata.get("past_team_runs")
        runs = list(previous) if isinstance(previous, list) else []
        if run not in runs:
            runs.append(run)
        metadata["past_team_runs"] = runs


def persist_member(history, session, project, *, run_id: str, team_name: str = "", agent_name: str = ""):
    """把会话的团队身份写回历史记录（DB 列 + metadata）；失败只记日志。"""
    try:
        if session is None or getattr(session, "is_temp", False) or history is None:
            return
        sid = str(getattr(session, "session_id", "") or "")
        if not sid:
            return
        meta = metadata_for(session)
        messages = list(getattr(session, "messages", None) or [])
        updated = history.update_session_by_id(
            sid,
            messages,
            team_run_id=run_id,
            team_name=team_name,
            agent_name=agent_name,
            team_members=None if run_id else "",
            metadata=meta,
        )
        if not updated:
            history.save_session(
                messages,
                title=str(getattr(session, "topic_summary", "") or getattr(session, "name", "") or ""),
                session_id=sid,
                project=meta.get("project") or project or "默认项目",
                team_run_id=run_id,
                team_name=team_name,
                agent_name=agent_name,
                metadata=meta,
                allow_empty=True,
            )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[team] 会话团队身份落库失败: {e}")


def label_departing_member(history, sid, session=None, record=None) -> str:
    """解除分组前给占位标题补上成员和任务名，保留用户改名及已有的会话标题。"""

    if history is None:
        return ""
    try:
        if record is None:
            record = history.peek_session_record(sid) or {}
        if record.get("user_edited_title") or getattr(session, "user_edited_title", False):
            return ""
        local = getattr(session, "topic_summary", "") or getattr(session, "name", "")
        saved = record.get("title") or record.get("name")
        if not is_default_title(local) or not is_default_title(saved):
            return ""
        identity = tools_team_members.session_team_meta(session) or (record.get("metadata") or {}).get("team") or {}
        role = identity.get("agent") or record.get("agent_name")
        run = identity.get("run_id") or record.get("team_run_id")
        if not role or not run:
            return ""
        subject = teams().get_team_title_for_run_id(run)
        if not subject or is_default_title(subject):
            subject = saved or local or identity.get("name") or "团队对话"
        # 同一团队允许有多个同名角色，与会话里来信的短标识保持一致。
        title = f"{tools_team_members.member_label(role, sid)} · {subject}"
        if not history.rename_session(sid, title, manual=False):
            return ""
        if session is not None:
            session.set_topic_summary(title)
        return title
    except Exception as exc:
        logger.debug(f"[team] 保留成员原有标题 {sid[:8]}: {exc}")
        return ""


def _has_member_content(messages) -> bool:
    return any(
        message_content.counts_as_session_input(message)
        or message.get("_delivery_id")
        or (message.get("role") in ("user", "assistant", "tool") and not message_content._is_hook_message(message))
        for message in messages
    )


def clear_member(history, sid, session, project, *, keep_empty=False) -> None:
    """清除一个会话的团队身份（会话 metadata + 历史库 team 列）。

    会话对象不在内存（后台未加载成员 / 解散批量清理）时也要把 DB 记录里的
    team_run_id/agent_name/metadata.team 清空——否则历史侧栏仍把它当团队成员，
    重新打开/发消息时 `_sync_team_markers_from_record` 会把它又拉回团队。
    """
    if not sid:
        return
    rec = history.get_session_by_session_id(sid, cache_messages=False) if history is not None else None
    meta = getattr(session, "metadata", None) or {}
    identity = meta.get("team") or {}
    run = (rec or {}).get("team_run_id") or identity.get("run_id") or ""
    local_content = _has_member_content(getattr(session, "messages", None) or ())
    saved_content = _has_member_content((rec or {}).get("messages") or ())
    if history is not None and run:
        history.prune_team_member_snapshot(run, sid)
        keep_placeholder = (rec or {}).get("user_edited_title") or (rec or {}).get("pinned")
        if not (keep_empty or local_content or saved_content or keep_placeholder):
            if rec is not None and not history.delete_history_by_id(sid, missing_ok=True):
                raise OSError(f"无法移除空团队成员会话: {sid[:8]}")
            if session is not None:
                _remember_team_link(getattr(session, "metadata", None), run)
                tools_team_members.set_session_team_meta(session, run_id="")
            return
    if session is not None:
        label_departing_member(history, sid, session=session)
        _remember_team_link(getattr(session, "metadata", None))
        try:
            tools_team_members.set_session_team_meta(session, run_id="")
        except Exception:  # noqa: BLE001
            pass
        if local_content or not saved_content:
            persist_member(history, session, project, run_id="", team_name="", agent_name="")
            return
        # 只加载了启动上下文的镜像不能覆盖存储中已有的正文。
    try:
        if history is None:
            return
        if not rec:
            return
        member_title = label_departing_member(history, sid, record=rec)
        meta = dict(rec.get("metadata") or {})
        _remember_team_link(meta, rec.get("team_run_id"))
        meta.pop("team", None)
        meta.pop("agent", None)
        messages = list(rec.get("messages") or [])
        updated = history.update_session_by_id(
            sid,
            messages,
            team_run_id="",
            team_name="",
            agent_name="",
            team_members="",
            metadata=meta,
        )
        if not updated:
            history.save_session(
                messages,
                title=member_title or str(rec.get("title") or rec.get("name") or ""),
                session_id=sid,
                project=str(rec.get("project") or "默认项目"),
                team_run_id="",
                team_name="",
                agent_name="",
                metadata=meta,
                allow_empty=True,
            )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[team] 清除会话团队身份失败 {sid[:8]}: {e}")


def mail_was_responded(session, mail) -> bool:
    """判断邮件是否被 LLM 实际响应过（修复 T23：收尾不误标 done）。

    标准：session.messages 中存在该邮件对应的 TeamMail user 消息
    （新信核对完整邮件 ID，旧信回退到发送方标识），且其后存在
    非 hook 的 assistant 消息（LLM 针对该邮件给出了回复）。
    未定位到邮件消息（可能未注入 session）→ 保守判定未处理（回滚 pending，
    宁可下次重复处理也不丢失）。
    """
    if not session or not session.messages:
        return False

    target_sender = tools_team_members.member_label(mail.get("from_agent", "?"), mail.get("from_window", "?"))
    full_sender = f"{mail.get('from_agent', '?')}@{mail.get('from_window', '?')}"
    mail_id = mail.get("id", "")
    marker_idx = -1
    for i, msg in enumerate(session.messages):
        if msg.get("_hook_event") != "TeamMail":
            continue
        envelope = msg.get("_team_mail") or {}
        delivery = str(msg.get("_delivery_id") or "")
        event = envelope.get("id") or (delivery.removeprefix("team-mail:") if delivery.startswith("team-mail:") else "")
        if mail_id and event:
            if event == mail_id:
                marker_idx = i
            continue
        content = msg.get("content", "")
        if isinstance(content, list):
            content = message_content.content_to_text(content)
        text = str(content)
        if mail_id and mail_id in text:
            marker_idx = i
            continue
        if (target_sender in text or full_sender in text) and "任务邮件" in text:
            # 无信封的历史消息还要核对正文，不能让同一发件人的旧回复确认新邮件。
            meta = message_content.extract_team_quote_meta(msg)
            if meta and meta["label"] in (target_sender, full_sender):
                expected = message_content.team_mail_content(mail).partition("\n\n")[2].strip()
                if expected and meta["body"] == expected:
                    marker_idx = i
    if marker_idx < 0:
        return False
    for msg in session.messages[marker_idx + 1 :]:
        if msg.get("role") == "assistant" and not msg.get("_hook_event"):
            return True
    return False


def last_assistant_text(session) -> str:
    """取最后一条非 hook 的 assistant 消息文本（作邮件处理结果）。"""
    if not session or not session.messages:
        return ""
    for msg in reversed(session.messages):
        if msg.get("role") == "assistant" and not msg.get("_hook_event"):
            content = msg.get("content", "")
            if isinstance(content, list):
                content = message_content.content_to_text(content)
            return content or ""
    return ""
