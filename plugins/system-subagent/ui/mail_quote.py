# -*- coding: utf-8 -*-
"""子代理给主智能体消息的正文「内联引用段」渲染与点击动作。

只负责展示：不改变 session.messages 的 role="user" 上下文身份（喂模型、reasoning 配对、
邮箱投递确认照旧）。视觉采用文档流内边条引用样式：透明底、无卡片外框、2px 引导线、弱化眉题。
"""
from __future__ import annotations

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

# 纯 CSS 内联在引用段末尾的 <style> 块内，随正文卡片主题样式表本身重渲染刷新：
# 颜色全部取自宿主文档表自带的 --text / --accent / --success / --accent-warm。
_QUOTE_CSS = """
.smp-quote {
    margin: 16px 0 6px 0;
    padding: 4px 0 4px 14px;
    border-left: 2px solid color-mix(in srgb, var(--accent) 38%, transparent);
    background: transparent;
    font-size: var(--dfx-font-size, 14px);
    line-height: 1.75;
}
.smp-quote.smp-q { border-left-color: color-mix(in srgb, var(--accent-warm) 58%, transparent); }
.smp-quote.smp-f { border-left-color: color-mix(in srgb, var(--success) 48%, transparent); }
.smp-quote .smp-head {
    display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px 10px;
    margin: 0 0 4px 0;
    font-size: calc(var(--dfx-font-size, 14px) - 1px);
    line-height: 1.45;
    color: var(--text-muted);
}
.smp-quote .smp-who { font-weight: 600; color: var(--text); font-size: calc(var(--dfx-font-size, 14px) - 1px); opacity: 0.86; }
.smp-quote .smp-verb { color: var(--text-muted); }
.smp-quote .smp-tag { font-size: calc(var(--dfx-font-size, 14px) - 1px); color: var(--accent-warm); font-weight: 500; margin-left: 4px; }
.smp-quote .smp-tag.answered { color: var(--text-muted); }
.smp-quote .smp-body {
    margin: 0; color: var(--text); opacity: 0.88;
    font-size: var(--dfx-font-size, 14px); line-height: 1.75;
    white-space: pre-wrap; overflow-wrap: anywhere;
}
.smp-quote .smp-body code {
    font-family: var(--dfx-mono-font, ui-monospace, SFMono-Regular, Menlo, monospace);
    font-size: calc(var(--dfx-font-size, 14px) - 1px);
    background: var(--row-hover, rgba(127, 127, 127, 0.1));
    border-radius: 4px; padding: 1px 5px;
}
.smp-quote .smp-foot { margin-top: 5px; font-size: calc(var(--dfx-font-size, 14px) - 1px); line-height: 1.5; }
.smp-quote .smp-foot .context-tag {
    display: inline; padding: 0; margin: 0; border: 0; border-radius: 0;
    background: transparent; font-weight: 400; font-size: inherit;
    color: var(--text-muted); text-decoration: none; cursor: pointer;
}
.smp-quote .smp-foot .context-tag:hover {
    background: transparent; color: var(--accent-text, var(--accent));
    text-decoration: underline;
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
    body_html = _render_inline_body(meta["body"])
    # data-content 仅放可安全穿越 console.log('pywebview_action:context|||..|||..') 的 ID token，
    # 不放包含中文/%/||| 的 JSON（JS 侧不做 encodeURIComponent）。
    open_token = meta["turn_id"] or meta["thread_id"] or meta["event_id"]
    foot = ""
    if open_token:
        safe_token = escape(open_token, quote=True)
        foot = (
            '<div class="smp-foot">'
            f'<span class="context-tag" data-type="{ACTION_NAME}" data-action="{ACTION_NAME}" '
            f'data-content="{safe_token}" title="在右侧查看该子代理的运行过程">查看子会话 ↗</span>'
            '</div>'
        )
    return (
        f"<style>{_QUOTE_CSS}</style>"
        f'<div class="{cls}" data-kind="{escape(kind, quote=True)}">'
        f'<div class="smp-head"><span class="smp-who">{who}</span>'
        f'<span class="smp-verb">· {verb}</span>{tag_html}</div>'
        f'<div class="smp-body">{body_html}</div>'
        f"{foot}</div>"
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
