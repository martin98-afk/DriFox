# -*- coding: utf-8 -*-
"""子代理给主智能体消息的正文「内联引用段」渲染与点击动作。

只负责展示：不改变 session.messages 的 role="user" 上下文身份（喂模型、reasoning 配对、
邮箱投递确认照旧）。状态、代理名与会话入口共用标题行，正文在下方独立排版。
"""

from __future__ import annotations

import hashlib
from html import escape
import json
import re
from typing import Any, Callable, Dict, Optional

CUSTOM_TYPE = "subagent_mail"
ACTION_NAME = "subagent-open-session"

_VERB_LABELS = {
    "report": "进展更新",
    "question": "向主智能体提问",
    "final": "任务完成",
}

# 使用宿主的折叠协议和主题变量，保持消息字号、配色和每封信的开合行为同步。
_QUOTE_CSS = """
.smp-quote {
    /* 与 InlinePanelHeader 对齐，字号跟随设置，图标及其底座保持固定。 */
    --smp-size: 24px;
    --smp-gap: 8px;
    --smp-muted: var(--text-secondary);
    --smp-detail: max(9px, calc(11px + (var(--dfx-font-size, 1rem) - 14px) * .6));
    --smp-tint: var(--accent);
    --smp-ink: color-mix(in srgb, var(--smp-tint) 53%, var(--text));
    font-size: var(--dfx-font-size, 1rem);
    color: var(--text);
    /* 消息视图水平留白 14px，运行栏为 10px。 */
    margin: .55em -4px;
    padding: 4px 0;
}
.smp-quote .smp-head, .smp-quote .smp-body {
    font-size: max(8px, calc(1em - 2px));
}
.smp-quote[data-kind="question"] { --smp-tint: var(--accent-warm); }
.smp-quote[data-kind="final"] { --smp-tint: var(--success); }
.smp-quote .smp-head { position: relative; }
.smp-quote .smp-head, .smp-quote .cm-collapsible__summary {
    display: flex; align-items: flex-start; gap: var(--smp-gap); min-width: 0;
}
.smp-quote .cm-collapsible__summary {
    flex: 1; width: auto; margin: 0; padding: 0 .25em 0 0;
    background: transparent; color: inherit; border: 0; cursor: pointer;
    font: inherit; line-height: 1.25; border-radius: 6px;
}
.smp-quote .smp-avatar {
    display: inline-flex; align-items: center; justify-content: center;
    width: var(--smp-size); height: var(--smp-size); flex: none;
    color: var(--accent);
    background: color-mix(in srgb, var(--accent) 7%, transparent);
    border-radius: 6px;
}
/* 与插件工作流图标一致的两个相连方框，避免 Servo 的内联 SVG 空白。 */
.smp-quote .smp-icon {
    position: relative; width: 16px; height: 16px;
}
.smp-quote .smp-icon::before, .smp-quote .smp-icon::after, .smp-quote .smp-icon i {
    content: ""; position: absolute; box-sizing: border-box;
    width: 6.67px; height: 6.67px; border: 1.33px solid; border-radius: 2px;
}
.smp-quote .smp-icon::before { top: 1.33px; left: 1.33px; }
.smp-quote .smp-icon::after { bottom: 1.33px; right: 1.33px; }
.smp-quote .smp-icon i {
    top: 7px; left: 4px; border-width: 0 0 1.33px 1.33px;
    width: 5px; height: 5px; border-radius: 0 0 0 2px;
}
.smp-quote .smp-id {
    display: flex; align-items: center; flex-wrap: wrap; min-width: 0;
    gap: 0 var(--smp-gap); min-height: var(--smp-size);
}
.smp-quote .smp-who {
    font-weight: 500; min-width: 0; overflow-wrap: anywhere;
}
.smp-quote .smp-state {
    display: inline-flex; gap: var(--smp-gap); align-items: center; flex: none;
}
.smp-quote .smp-verb, .smp-quote .smp-tag {
    flex: none; font-size: var(--smp-detail); line-height: 1.4; color: var(--smp-ink);
    display: inline-flex; align-items: center; gap: .45em; white-space: nowrap;
}
.smp-quote .smp-tag.answered { color: var(--smp-muted); }
.smp-quote .smp-verb::before, .smp-quote .smp-tag::before {
    content: ""; width: 5px; height: 5px; border-radius: 50%; background: var(--smp-tint);
}
.smp-quote .smp-tag.answered::before { background: currentColor; }
.smp-quote .smp-caret {
    flex: none; width: 6px; height: 6px; margin-right: 3px;
    color: var(--smp-muted); transform: rotate(-45deg);
    border-right: 1.65px solid; border-bottom: 1.65px solid;
}
.smp-quote[data-expanded="true"] .smp-caret { transform: translateY(-1px) rotate(45deg); }
.smp-quote .cm-collapsible__summary:hover .smp-caret { color: var(--text); }
.smp-quote[data-expanded="false"] .cm-collapsible__summary::after {
    content: attr(data-preview); font-size: var(--smp-detail); color: var(--smp-muted);
    flex: 1 1 0; min-width: 0; line-height: 24px; max-height: 24px;
    overflow: hidden; white-space: normal; word-break: break-all;
}
.smp-quote .smp-foot { flex: none; display: flex; }
.smp-quote .smp-foot .context-tag {
    display: inline-flex; align-items: center; gap: 6px; box-sizing: border-box;
    min-width: 24px; min-height: 24px; padding: 2px 5px; margin: 0; border: 0; border-radius: 6px;
    background: transparent; color: var(--smp-muted); cursor: pointer;
    font: inherit; font-size: var(--smp-detail); line-height: 1.4; white-space: nowrap;
}
.smp-quote .smp-foot .context-tag::before {
    content: ""; width: 12px; height: 10px;
    border: 1.33px solid; border-radius: 2px;
    background: linear-gradient(to right, transparent 63%, currentColor 63% 74%, transparent 74%);
}
.smp-quote .smp-foot .context-tag:hover { background: var(--row-hover); color: var(--text); }
.smp-quote .cm-collapsible__summary:focus:not(:focus-visible) { box-shadow: none; }
.smp-quote .smp-head button:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
@media (prefers-reduced-motion: no-preference) {
    html:not([data-reduce-motion]) .smp-quote .smp-caret { transition: transform 140ms ease; }
}
.smp-quote .smp-body {
    padding-top: 2px; padding-left: calc(var(--smp-size) + var(--smp-gap));
    line-height: 1.55; white-space: pre-wrap; overflow-wrap: anywhere;
}
.smp-quote[data-expanded="true"] .smp-head::before {
    content: ""; position: absolute; left: calc(var(--smp-size) * .5); pointer-events: none;
    top: calc(var(--smp-size) + 2px); bottom: calc(-.775em - 2px);
    width: 14px; border-bottom-left-radius: 8px;
    border-left: 1.5px solid; border-bottom: 1.5px solid;
    color: color-mix(in srgb, var(--text-muted) 44%, transparent);
}
.smp-quote .smp-body code {
    font-family: var(--dfx-font-mono, monospace); font-size: .91em;
    padding: .06em .28em; border-radius: .26em;
    --panel-soft: color-mix(in srgb, var(--text) 6%, transparent);
    white-space: pre-wrap; overflow-wrap: anywhere;
}
@media (max-width: 420px) {
    .smp-quote .smp-foot .context-tag span { display: none; }
    .smp-quote[data-expanded="false"] .cm-collapsible__summary { flex-wrap: wrap; row-gap: 0; }
    .smp-quote[data-expanded="false"] .smp-id { flex: 1 1 0; }
    .smp-quote[data-expanded="false"] .cm-collapsible__summary::after {
        flex-basis: 100%; margin-left: calc(var(--smp-size) + var(--smp-gap));
    }
}
@media (max-width: 340px) {
    .smp-quote .smp-id { gap: 0 .4em; }
    .smp-quote .smp-state { gap: .4em; }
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


# 回信只解析行内代码和加粗，所有内容仍经过 HTML 转义，不执行嵌入内容。
_INLINE = re.compile(r"`([^`\n]+)`|\*\*(?!\s)([^*\n]+?)(?<!\s)\*\*")


def _wrap_identifiers(escaped: str) -> str:
    # Servo 在行内代码中仍可能忽略 overflow-wrap。用软换行点保留复制原文和英文单词边界。
    def split(match: re.Match[str]) -> str:
        # 优先在连接符后换行，避免把文件扩展名单独拆开。
        return "<wbr>".join(re.findall(r"[^_-]{1,12}[_-]?|[_-]", match[0]))

    return re.sub(r"[\w.-]{14,}", split, escaped, flags=re.ASCII)


def _render_inline_body(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        if match[1]:
            return f"<code>{match[1]}</code>"
        return f"<strong>{match[2]}</strong>"

    return _INLINE.sub(replace, _wrap_identifiers(escape(text)))


def render_subagent_mail_quote(data: Dict[str, Any], context: Any = None) -> str:
    """供 register_content_renderer 注册：data → 内联引用段 HTML。"""
    meta = _clean_meta(data)
    if not meta:
        return ""
    kind = meta["kind"]
    who = escape(meta["label"])
    status = f'<span class="smp-verb">{_VERB_LABELS[kind]}</span>'
    if kind == "question":
        status = (
            '<span class="smp-tag answered">已回复</span>'
            if data.get("answered") is True
            else '<span class="smp-tag">待回复</span>'
        )
    body = meta["body"]
    body_html = _render_inline_body(body)
    expanded = "false" if len(body) > 160 or body.count("\n") >= 4 else "true"
    first_line = body.partition("\n")[0].strip()
    first_line = _INLINE.sub(lambda part: part[1] or part[2], first_line)
    preview = escape(first_line[:80] + ("…" if len(first_line) > 80 else ""))
    # 同一 turn 可有多封回报。按投递保留手动开合状态，旧消息没有事件 ID 时按内容区分。
    identity = meta["event_id"] or json.dumps([meta["thread_id"], meta["turn_id"], kind, meta["label"], body])
    block_key = hashlib.blake2s(identity.encode("utf-8"), digest_size=12).hexdigest()
    # 使用 data-type 派发 context-tag。宿主会把 button[data-action] 优先当成代码按钮。
    open_token = meta["turn_id"] or meta["thread_id"] or meta["event_id"]
    session_link = ""
    if open_token:
        safe_token = escape(open_token, quote=True)
        session_link = (
            '<span class="smp-foot">'
            f'<button type="button" class="context-tag" data-type="{ACTION_NAME}" '
            f'data-content="{safe_token}" title="查看子会话" aria-label="查看 {who} 的子会话">'
            "<span>子会话</span></button></span>"
        )
    return (
        f"<style>{_QUOTE_CSS}</style>"
        f'<div class="smp-quote cm-collapsible" data-kind="{kind}" '
        f'data-block-key="smp-{block_key}" data-expanded="{expanded}">'
        '<div class="smp-head">'
        f'<button type="button" class="cm-collapsible__summary" aria-expanded="{expanded}" '
        f'data-preview="{preview}" title="{who} · {_VERB_LABELS[kind]}，展开或收起回信">'
        '<span class="smp-avatar"><span class="smp-icon" aria-hidden="true"><i></i></span></span>'
        f'<span class="smp-id"><span class="smp-who">{_wrap_identifiers(who)}</span><span class="smp-state">{status}'
        f'<span class="smp-caret" aria-hidden="true"></span></span></span></button>{session_link}</div>'
        f'<div class="cm-collapsible__body"><div class="smp-body">{body_html}</div></div></div>'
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
