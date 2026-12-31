# -*- coding: utf-8 -*-
"""子代理给主智能体消息的正文「内联引用段」渲染与点击动作。

只负责展示：不改变 session.messages 的 role="user" 上下文身份（喂模型、reasoning 配对、
邮箱投递确认照旧）。状态、代理名与会话入口共用标题行，正文在下方独立排版。
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, Optional

CUSTOM_TYPE = "subagent_mail"
ACTION_NAME = "subagent-open-session"

_VERB_LABELS = {
    "report": "进展更新",
    "question": "向主智能体提问",
    "final": "任务完成",
}


def _clean_meta(data: Any) -> Dict[str, str]:
    if not isinstance(data, dict):
        return {}
    kind = str(data.get("kind") or "report")
    if kind not in _VERB_LABELS:
        kind = "report"
    label = str(data.get("label") or data.get("agent") or "子代理").strip() or "子代理"
    body = str(data.get("body") or "").strip()
    # 热重载前已在卡片上的旧信封也走引擎的公开回复规则。
    if "<think" in body.lower():
        from drifox_zero.sdk import use

        body = use("service.runtime_service:delegation").visible_reply(body) or "无执行结果"
    thread_id = str(data.get("thread_id") or "").strip()
    turn_id = str(data.get("turn_id") or "").strip()
    event_id = str(data.get("event_id") or "").strip()
    if not body.strip():
        return {}
    return {
        "kind": kind,
        "label": label,
        "body": body,
        "thread_id": thread_id,
        "turn_id": turn_id,
        "event_id": event_id,
    }


def render_subagent_mail_quote(data: Dict[str, Any], context: Any = None) -> str:
    """供 register_content_renderer 注册：data → 内联引用段 HTML。"""
    meta = _clean_meta(data)
    if not meta:
        return ""
    kind = meta["kind"]
    from drifox_zero.sdk import render_agent_quote

    # 同一轮可有多封回报。旧消息没有投递号时按内容区分。
    identity = meta["event_id"] or json.dumps([meta["thread_id"], meta["turn_id"], kind, meta["label"], meta["body"]])
    return render_agent_quote(
        label=meta["label"],
        body=meta["body"],
        kind=kind,
        description=_VERB_LABELS[kind],
        identity=identity,
        action=ACTION_NAME,
        token=meta["turn_id"] or meta["thread_id"] or meta["event_id"],
        link_label="子会话",
        answered=(data.get("answered") is True) if kind == "question" else None,
    )


_caps_for: Callable[..., Any]


def _default_caps_for(name: str, surface: str = "ui"):
    from drifox_zero.sdk import caps_for

    return caps_for(name, surface=surface)


# 模块内可注入替身（测试用）；运行时默认走 SDK caps_for。
_defaults = _default_caps_for


def handle_open_session(content: str, ctx: Optional[Dict[str, Any]] = None) -> None:
    """点击回信右侧的「子会话」：复用右侧现有 SubAgentSessionCard，不开重复卡片。

    content 为投递信封里的 turn_id（同持久任务表 task_id）；若拿 turn_id 查不到日志，
    兜底用 thread_id 询问运行中的 manager 最新 task_id。
    """
    from loguru import logger

    token = str(content or "").strip()
    ctx = ctx or {}
    mw = ctx.get("main_widget")
    if not token:
        return

    # 若 content 是带 JSON 结构的兼容入参，也能解出 ID 和备援 thread_id
    thread_id = token  # 早期投递只有一个纯文本线程 ID。
    label = "子代理"
    if token.startswith("{"):
        try:
            parsed = json.loads(token)
            if isinstance(parsed, dict):
                turn_id = str(parsed.get("turn_id") or "").strip()
                thread_id = str(parsed.get("thread_id") or "").strip()
                label = str(parsed.get("label") or parsed.get("agent") or label).strip()
                token = turn_id or thread_id
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[system-subagent] 会话引用参数解析失败: {exc}")

    manager = None
    if callable(getattr(mw, "_subagent_service", None)):
        try:
            manager = mw._subagent_service()
        except Exception:  # noqa: BLE001
            manager = None

    cap_fn = globals().get("_caps_for") or _defaults
    data = None
    if manager is not None and hasattr(manager, "get_task_logs"):
        for cand in dict.fromkeys((token, thread_id)):
            if not cand:
                continue
            got = manager.get_task_logs(cand)
            if got and got.get("found"):
                data = got
                token = cand
                break

    if data is None:
        # 兜底尝试运行管理器把 thread_id 转为最新一轮 turn_id
        win_id = str(ctx.get("window_id") or "") or str(getattr(mw, "_window_id", "") or "")
        if thread_id and win_id and manager is not None and hasattr(manager, "list_active_tasks"):
            try:
                tasks = manager.list_active_tasks() or []
                for t in tasks:
                    if str(t.get("thread_id") or "") == thread_id:
                        cand = str(t.get("task_id") or "")
                        if not cand or cand in (token, thread_id):
                            continue
                        got = manager.get_task_logs(cand)
                        if got and got.get("found"):
                            data, token = got, cand
                            break
            except Exception:  # noqa: BLE001
                pass

    try:
        service = cap_fn("service.system-subagent:subagent_session", surface="ui")
    except TypeError:
        service = cap_fn("service.system-subagent:subagent_session")
    if service is None:
        logger.warning("[system-subagent] 点击引用段查看子会话失败：会话卡服务未加载")
        return
    if data is None:
        logger.warning(f"[system-subagent] 点击引用段查看子会话失败：任务日志未找到 task={token[:12]}")
        return

    summary = dict(data.get("summary") or {})
    summary["status"] = data.get("status", summary.get("status", "unknown"))
    agent_name = str(summary.get("display_name") or summary.get("agent_name") or label)
    service(
        "show",
        task_id=token,
        agent_name=agent_name,
        logs=data.get("logs") or [],
        summary=summary,
        logs_provider=(lambda: manager.get_task_logs(token)) if manager is not None else None,
    )


def register_mail_quote_renderer(registry: Any, get_host: Optional[Callable[[], Any]] = None) -> None:
    """在 system-subagent 的 register_ui 中调用：注册引用段渲染器与点击查看动作。"""
    registry["ui.slots"](
        "register",
        slot="message:content",
        entry_id=CUSTOM_TYPE,
        render_func=render_subagent_mail_quote,
        priority=20,
        metadata={"description": "子代理发给主智能体消息的内联引用段"},
    )
    registry["ui.slots"](
        "register",
        slot="welcome:action",
        entry_id=ACTION_NAME,
        handler=handle_open_session,
        metadata={"description": "子代理消息面引用段「查看子会话」"},
    )
