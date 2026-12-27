"""子代理会话中的轮次标题。沿用消息正文的主题与字号。"""

from html import escape

from .session_card import _STATUS_LABELS

_CSS = """
.subagent-turn {
    margin: 24px 0 12px; color: var(--text);
    font-size: var(--dfx-font-size, 14px); line-height: 1.55;
}
.subagent-turn.first { margin-top: 2px; }
.subagent-turn .st-row {
    display: flex; align-items: center; gap: 10px;
    font-size: calc(var(--dfx-font-size, 14px) - 1px);
}
.subagent-turn .st-number {
    font-weight: 600; white-space: nowrap; padding: 2px 9px;
    background: color-mix(in srgb, var(--accent) 12%, transparent);
    color: var(--accent-text, var(--accent)); border-radius: 6px;
}
.subagent-turn .st-line {
    flex: 1; height: 1px; background: color-mix(in srgb, var(--text) 20%, transparent);
}
.subagent-turn .st-state { display: flex; align-items: center; gap: 6px; color: var(--text-muted); }
.subagent-turn .st-dot { width: 7px; height: 7px; background: var(--text-muted); border-radius: 50%; }
.subagent-turn .st-dot.done { background: var(--success); }
.subagent-turn .st-dot.active { background: var(--accent); }
.subagent-turn .st-dot.warn { background: var(--accent-warm); }
.subagent-turn .st-prompt { margin-top: 8px; font-weight: 600; overflow-wrap: anywhere; }
.subagent-input {
    margin: 12px 0; border-left: 2px solid var(--accent); padding-left: 10px;
    color: var(--text); white-space: pre-wrap; overflow-wrap: anywhere;
}
"""


def render_input(data: dict, context=None) -> str:
    body = escape(str(data.get("input") or ""))
    return f'<style>{_CSS}</style><div class="subagent-input"><b>补充说明</b>　{body}</div>'


def render_turn(data: dict, context=None) -> str:
    """只渲染白名单状态和转义后的任务文本，日志按正文既有方式渲染。"""
    number = int(data.get("number") or 1)
    status = str(data.get("status") or "")
    prompt = " ".join(str(data.get("prompt") or "").split())
    if len(prompt) > 120:
        prompt = prompt[:119] + "…"
    task = f'<div class="st-prompt">{escape(prompt)}</div>' if prompt else ""
    state = ""
    if status in _STATUS_LABELS:
        tone = {"finished": "done", "running": "active", "cancelled": "stopped"}.get(status, "warn")
        state = f'<span class="st-state"><i class="st-dot {tone}"></i>{_STATUS_LABELS[status]}</span>'
    cls = "subagent-turn first" if number == 1 else "subagent-turn"
    return (
        f'<style>{_CSS}</style><div class="{cls}"><div class="st-row">'
        f'<span class="st-number">第 {number} 轮</span><span class="st-line"></span>{state}'
        f"</div>{task}</div>"
    )
