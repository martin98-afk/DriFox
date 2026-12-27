"""可折叠的智能体来信。调用方提供文案、稳定键和已注册的会话动作，正文按纯文本处理。"""

import hashlib
from html import escape
import re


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
/* 独立输入卡已有消息间距和悬停操作行。 */
.smp-quote[data-standalone="true"] { margin-block: 0; padding-block: 0; }
.smp-quote .smp-head, .smp-quote .smp-body {
    font-size: max(8px, calc(1em - 2px));
}
.smp-quote[data-kind="question"], .smp-quote[data-kind="approval"] { --smp-tint: var(--accent-warm); }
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
.smp-quote .smp-icon::before, .smp-quote .smp-icon::after {
    box-shadow: inset 0 0 0 .35px currentColor;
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
    font-weight: 550; letter-spacing: -.01em; min-width: 0; overflow-wrap: anywhere;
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


def render_agent_quote(
    *,
    label: str,
    body: str,
    kind: str,
    description: str,
    identity: str,
    action: str,
    token: str,
    link_label: str,
    answered: bool | None = None,
    standalone: bool = False,
    collapsed: bool = False,
) -> str:
    """输出可在消息视图中原位更新的引用，标题折叠和右侧操作互相独立。"""
    who = escape(label)
    status = f'<span class="smp-verb">{escape(description)}</span>'
    if answered is not None:
        status = (
            '<span class="smp-tag answered">已回复</span>'
            if answered
            else '<span class="smp-tag">待回复</span>'
        )
    body_html = _render_inline_body(body)
    expanded = "false" if collapsed or len(body) > 160 or body.count("\n") >= 4 else "true"
    first_line = body.partition("\n")[0].strip()
    first_line = _INLINE.sub(lambda part: part[1] or part[2], first_line)
    preview = escape(first_line[:80] + ("…" if len(first_line) > 80 else ""))
    block_key = hashlib.blake2s(identity.encode("utf-8"), digest_size=12).hexdigest()
    # data-type 派发 context-tag。宿主会优先把 button[data-action] 当成代码按钮。
    session_link = ""
    if action and token:
        link = escape(link_label)
        session_link = (
            '<span class="smp-foot">'
            f'<button type="button" class="context-tag" data-type="{escape(action)}" '
            f'data-content="{escape(token)}" title="查看{link}" aria-label="查看 {who} 的{link}">'
            f"<span>{link}</span></button></span>"
        )
    return (
        f"<style>{_QUOTE_CSS}</style>"
        f'<div class="smp-quote cm-collapsible" data-kind="{escape(kind)}" '
        f'data-standalone="{str(standalone).lower()}" data-block-key="smp-{block_key}" data-expanded="{expanded}">'
        '<div class="smp-head">'
        f'<button type="button" class="cm-collapsible__summary" aria-expanded="{expanded}" '
        f'data-preview="{preview}" title="{who} · {escape(description)}，展开或收起回信">'
        '<span class="smp-avatar"><span class="smp-icon" aria-hidden="true"><i></i></span></span>'
        f'<span class="smp-id"><span class="smp-who">{_wrap_identifiers(who)}</span><span class="smp-state">{status}'
        f'<span class="smp-caret" aria-hidden="true"></span></span></span></button>{session_link}</div>'
        f'<div class="cm-collapsible__body"><div class="smp-body">{body_html}</div></div></div>'
    )
