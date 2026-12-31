"""读取当前团队的会话身份和消息归属，兼容未绑定团队的窗口。"""

from __future__ import annotations

from pathlib import Path

from .session_support import _mw_attr


def _mw_team_current_session_id(widget) -> str:
    """widget 当前 UI 绑定会话 id（空串=无）。"""
    return str(_mw_attr(widget, "_current_session_id", "") or "")


def _mw_team_runtime(manager, backend, run_id: str, origin: str = "") -> str:
    from ...dependencies import agent_runtimes

    return agent_runtimes.team_choice(manager, backend, run_id, origin)


def _mw_team_member_id(widget) -> str:
    """widget 当前会话的团队成员身份 id（会话化：session_id；无会话上下文回退窗口 id）。"""
    sid = _mw_team_current_session_id(widget)
    if sid:
        return sid
    return str(_mw_attr(widget, "_window_id", "") or "")


def _mw_team_is_bound_member(widget, member_id, *, strict: bool = False) -> bool:
    """member_id 是否即「当前 UI 绑定会话」。

    strict=False：无会话上下文（旧窗口单会话路径/测试替身）时视为绑定（向后兼容）。
    """
    sid = _mw_team_current_session_id(widget)
    if not sid:
        return not strict
    return str(member_id) == sid


def _mw_team_known_ids(widget, member_id):
    """取某成员会话的已知邮件 id 集合（按会话隔离）。"""
    known = _mw_attr(widget, "_team_known_ids", None)
    if not isinstance(known, dict):
        known = {}
        try:
            widget.__dict__["_team_known_ids"] = known
        except Exception:
            pass
    if str(member_id) not in known:
        known[str(member_id)] = set()
    return known[str(member_id)]


def _mw_team_injected_list(widget, member_id):
    """取某成员会话的 hook 注入邮件跟踪列表。"""
    bucket = _mw_attr(widget, "_team_injected_by_session", None)
    if not isinstance(bucket, dict):
        bucket = {}
        try:
            widget.__dict__["_team_injected_by_session"] = bucket
        except Exception:
            pass
    if str(member_id) not in bucket:
        bucket[str(member_id)] = []
    return bucket[str(member_id)]


def _member_mail_context(widget, mid: str):
    contexts = _mw_attr(widget, "_team_mail_ctx", {})
    ctx = contexts.get(mid) if isinstance(contexts, dict) else None
    if ctx is None and _mw_team_is_bound_member(widget, mid):
        ctx = _mw_attr(widget, "_current_team_mail")
    return ctx if isinstance(ctx, dict) else None


def _release_team_mail(widget, mid: str, expected) -> None:
    # 状态回调可能在原调用返回前就派发下一封。只有原投递能释放自己的锁。
    if _member_mail_context(widget, mid) is not expected:
        return
    contexts = _mw_attr(widget, "_team_mail_ctx")
    if isinstance(contexts, dict):
        contexts.pop(mid, None)
    processing = _mw_attr(widget, "_team_processing_sessions")
    if processing is not None:
        processing.discard(mid)
    if _mw_team_is_bound_member(widget, mid):
        widget._current_team_mail = None
        widget._team_processing = False


def _remaining_team_mail(widget, manager, mid: str, seen: set):
    """先处理窗口注入的邮件，再按当时的运行状态补查。每个 ID 只结算一次。"""
    bucket = _mw_attr(widget, "_team_injected_by_session")
    injected = []
    if isinstance(bucket, dict) and mid in bucket:
        injected, bucket[mid] = bucket[mid] or [], []
    if not injected and _mw_team_is_bound_member(widget, mid):
        legacy = _mw_attr(widget, "_injected_team_mails")
        if legacy:
            injected = list(legacy)
            legacy.clear()
    for ctx in injected:
        mail = ctx["mail"]
        if mail["id"] not in seen:
            seen.add(mail["id"])
            yield mail
    if active := _member_mail_context(widget, mid):
        seen.add(active["mail"]["id"])
    for mail in manager.get_running_tasks(mid):
        if mail["id"] not in seen:
            seen.add(mail["id"])
            yield mail


def _mw_team_member_ids(widget) -> list:
    """当前团队成员身份集合（session_id 列表）。"""
    try:
        tm = widget._get_team_manager()
        return [str(m.get("window_id") or "") for m in tm.get_members() if m.get("window_id")]
    except Exception:
        return []


def _mw_member_id_from_mailbox_path(widget, path: str) -> str:
    """由 mailbox 目录路径反查成员身份（session_id）；不是已知成员返回空串。"""
    try:
        name = Path(path).name if path else ""
    except Exception:
        return ""
    if not name:
        return ""
    try:
        tm = widget._get_team_manager()
        if tm.is_team_member(name):
            return name
    except Exception:
        pass
    try:
        if name in _mw_team_member_ids(widget):
            return name
    except Exception:
        pass
    return ""
