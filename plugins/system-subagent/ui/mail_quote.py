# -*- coding: utf-8 -*-
"""子代理给主智能体消息的正文「内联引用段」渲染与点击动作。

只负责展示：不改变 session.messages 的 role="user" 上下文身份（喂模型、reasoning 配对、
邮箱投递确认照旧）。状态、代理名与会话入口共用标题行，正文在下方独立排版。
"""
from __future__ import annotations

import hashlib
from html import escape
import json
from typing import Any, Callable, Dict, Optional

CUSTOM_TYPE = "subagent_mail"
ACTION_NAME = "subagent-open-session"

_VERB_LABELS = {
    "report": "回报进展",
    "question": "向你提问",
    "final": "任务完成",
}

# 取宿主的主题变量和根字号，切换主题或调整字体时无需重建引用段。
_QUOTE_CSS = """
.smp-quote {
    --smp-tone: var(--accent);
    --smp-ink: color-mix(in srgb, var(--smp-tone) 52%, var(--text));
    margin: 14px 0 8px;
    padding: 10px 14px;
    border: 1px solid color-mix(in srgb, var(--smp-tone) 18%, transparent);
    border-radius: var(--r-md, 10px);
    background: color-mix(in srgb, var(--smp-tone) 5%, transparent);
    font-size: var(--dfx-font-size, 1rem);
    color: var(--text);
}
.smp-quote.smp-q { --smp-tone: var(--accent-warm); }
.smp-quote.smp-f { --smp-tone: var(--success); }
.smp-quote .smp-head {
    display: flex; flex-wrap: wrap; align-items: center; gap: 4px 7px;
    font-size: 0.9em; line-height: 1.45;
}
.smp-quote .cm-collapsible__summary {
    flex: 1 1 auto; min-width: 0; width: auto; padding: 0;
    flex-wrap: wrap; gap: 4px 7px; color: inherit; font: inherit;
}
.smp-quote .cm-collapsible__summary::before {
    content: ""; width: 0.4em; height: 0.4em; margin-right: 3px;
    border-right: 0.12em solid; border-bottom: 0.12em solid;
    transform: rotate(-45deg); color: var(--text-muted);
}
.smp-quote[data-expanded="true"] .cm-collapsible__summary::before {
    transform: translateY(-0.1em) rotate(45deg);
}
.smp-quote[data-expanded="false"] .cm-collapsible__summary::after {
    content: attr(data-preview); flex: 1 1 5em; min-width: 0;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; color: var(--text-muted);
}
.smp-quote .cm-collapsible__summary:hover::before { color: var(--smp-ink); }
.smp-quote .smp-who {
    display: inline-flex; align-items: center; gap: 7px; min-width: 0;
    overflow-wrap: anywhere; font-weight: 600;
}
/* Servo 中内联 SVG 可能只显示圆底，状态符号直接由 CSS 绘制。 */
.smp-quote .smp-icon {
    display: inline-flex; align-items: center; justify-content: center;
    flex: none; width: 1.6em; height: 1.6em; line-height: 1;
    border-radius: 50%; color: var(--smp-ink);
    background: color-mix(in srgb, var(--smp-tone) 15%, transparent);
}
.smp-quote[data-kind="report"] .smp-icon::before {
    content: ""; width: 0.2em; height: 0.2em; border-radius: 50%;
    background: currentColor; box-shadow: -0.34em 0 currentColor, 0.34em 0 currentColor;
}
.smp-quote[data-kind="question"] .smp-icon::before {
    content: "?"; font-weight: 700;
}
.smp-quote[data-kind="final"] .smp-icon::before {
    content: ""; width: 0.67em; height: 0.32em; margin-bottom: 0.16em;
    border-left: 0.14em solid; border-bottom: 0.14em solid; transform: rotate(-45deg);
}
.smp-quote .smp-verb { color: var(--smp-ink); white-space: nowrap; }
.smp-quote .smp-tag {
    padding: 1px 6px; border-radius: 6px; color: var(--smp-ink);
    background: color-mix(in srgb, var(--smp-tone) 14%, transparent);
    font-size: 0.92em; font-weight: 500; white-space: nowrap;
}
.smp-quote .smp-tag.answered { color: var(--text-muted); background: var(--row-hover); }
.smp-quote .smp-body {
    padding-top: 4px; line-height: 1.65; white-space: pre-wrap; overflow-wrap: anywhere;
}
.smp-quote .smp-body code {
    font-family: var(--dfx-font-mono, monospace); font-size: 0.93em;
    padding: 1px 5px; border-radius: 4px;
}
.smp-quote .smp-foot { margin-left: auto; white-space: nowrap; }
.smp-quote .smp-foot .context-tag {
    padding: 2px 6px; margin: 0 -6px 0 0; border: 0; border-radius: 6px;
    background: transparent; color: var(--text-muted); cursor: pointer;
    font-weight: 400; font-size: inherit; vertical-align: baseline;
}
.smp-quote .smp-foot .context-tag:hover {
    background: var(--row-hover); color: var(--text);
}
"""

def _clean_meta(data: Any) -> Dict[str, str]:
    if not isinstance(data, dict):
        return {}
    kind = str(data.get("kind") or "report")
    if kind not in _VERB_LABELS:
        kind = "report"
    label = str(data.get("label") or data.get("agent") or "子代理").strip() or "子代理"
    body = str(data.get("body") or "").strip()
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


def _render_inline_body(text: str) -> str:
    """转义正文并把 `` `inline code` `` 渲染为 `<code>`，其余纯文本保留 pre-wrap 换行。"""
    import re

    parts = re.split(r"(`[^`\n]+`)", str(text or ""))
    out = []
    for part in parts:
        if len(part) >= 3 and part.startswith("`") and part.endswith("`"):
            out.append(f"<code>{escape(part[1:-1])}</code>")
        else:
            out.append(escape(part))
    return "".join(out)


def render_subagent_mail_quote(data: Dict[str, Any], context: Any = None) -> str:
    """供 register_content_renderer 注册：data → 内联引用段 HTML。"""
    meta = _clean_meta(data)
    if not meta:
        return ""
    kind = meta["kind"]
    cls = "smp-quote" + (" smp-q" if kind == "question" else (" smp-f" if kind == "final" else ""))
    who = escape(meta["label"])
    verb = escape(_VERB_LABELS[kind])
    tag_html = ""
    if kind == "question":
        tag_html = (
            '<span class="smp-tag answered">已回复</span>'
            if data.get("answered") is True
            else '<span class="smp-tag">待回复</span>'
        )
    body = meta["body"]
    body_html = _render_inline_body(body)
    expanded = "false" if len(body) > 160 or body.count("\n") >= 4 else "true"
    first_line = body.partition("\n")[0].strip()
    preview = escape(first_line[:80] + ("…" if len(first_line) > 80 else ""))
    # 同一 turn 可有多封回报。按投递保留手动开合状态，旧消息没有事件 ID 时按内容区分。
    identity = meta["event_id"] or json.dumps([meta["thread_id"], meta["turn_id"], kind, meta["label"], body])
    block_key = hashlib.blake2s(identity.encode("utf-8"), digest_size=12).hexdigest()
    # data-content 仅放可安全穿越 console.log('pywebview_action:context|||..|||..') 的 ID token，
    # 不放包含中文/%/||| 的 JSON（JS 侧不做 encodeURIComponent）。
    open_token = meta["turn_id"] or meta["thread_id"] or meta["event_id"]
    session_link = ""
    if open_token:
        safe_token = escape(open_token, quote=True)
        session_link = (
            '<span class="smp-foot">'
            f'<span class="context-tag" data-type="{ACTION_NAME}" data-action="{ACTION_NAME}" '
            f'data-content="{safe_token}" title="在右侧查看该子代理的运行过程">查看子会话 ↗</span>'
            '</span>'
        )
    return (
        f"<style>{_QUOTE_CSS}</style>"
        f'<div class="{cls} cm-collapsible" data-kind="{escape(kind, quote=True)}" '
        f'data-block-key="smp-{block_key}" data-expanded="{expanded}">'
        '<div class="smp-head">'
        f'<button type="button" class="cm-collapsible__summary" aria-expanded="{expanded}" '
        f'data-preview="{preview}" title="展开或收起子代理消息"><span class="smp-who">'
        f'<span class="smp-icon" aria-hidden="true"></span>{who}</span>'
        f'<span class="smp-verb">· {verb}</span>{tag_html}</button>{session_link}</div>'
        f'<div class="cm-collapsible__body"><div class="smp-body">{body_html}</div></div></div>'
    )


_caps_for: Callable[..., Any]


def _default_caps_for(name: str, surface: str = "ui"):
    from drifox_zero.sdk import caps_for

    return caps_for(name, surface=surface)


# 模块内可注入替身（测试用）；运行时默认走 SDK caps_for。
_defaults = _default_caps_for


def handle_open_session(content: str, ctx: Optional[Dict[str, Any]] = None) -> None:
    """点击引用段的「查看子会话 ↗」：复用右侧现有 SubAgentSessionCard，不开重复卡片。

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
    thread_id = ""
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
        for cand in [token, thread_id]:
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
    registry.register_content_renderer(
        plugin_name="system-subagent",
        type_name=CUSTOM_TYPE,
        render_func=render_subagent_mail_quote,
        priority=20,
        metadata={"description": "子代理发给主智能体消息的内联引用段"},
    )
    registry.register_welcome_action(
        plugin_name="system-subagent",
        action=ACTION_NAME,
        handler=handle_open_session,
        metadata={"description": "子代理消息面引用段「查看子会话」"},
    )
