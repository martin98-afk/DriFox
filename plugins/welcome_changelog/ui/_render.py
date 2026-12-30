# -*- coding: utf-8 -*-
"""欢迎卡片「更新」tab — 渲染逻辑 + CSS/JS 内嵌。

register_welcome_tab 的 render_func 入口 ``render_changelog(ctx)`` 返回完整 HTML
片段（含样式、版本列表和说明正文），由主程序 markdown 管线拼到 viewer。

状态机（与 ``_fetcher`` 协同）：
- 缓存空 → 返回 loading 占位 + 触发 ``start_fetch()``（幂等）
- 缓存有 last_error → 返回错误占位
- 缓存命中 → 渲染版本列表
- fetcher 完成 → 写缓存 + 派发 ``EV_WELCOME_TAB_REFRESHED`` → 卡片重渲 → 命中缓存
"""

from __future__ import annotations

from html import escape
from typing import Any, Dict

from drifox_zero.sdk import scale_font_size

from . import _fetcher

RETRY_ACTION = "changelog-retry"

_TAG_FONT_PX = scale_font_size(12)
_TINY_FONT_PX = scale_font_size(10)


def render_changelog(ctx: Dict[str, Any]) -> str:
    """render_func 入口（被 UIPluginRegistry 调用，ctx 由主程序注入主题/窗口信息）

    签名要求：``(context: dict) -> str(HTML 片段)``
    """
    state = _fetcher.get_cached_state()
    releases = state["releases"]
    last_error = state.get("last_error")
    loading = state.get("loading")

    if releases is not None:
        if not releases:
            return '<div class="welcome-empty">暂时还没有发布记录。</div>'
        return _render_body(releases)
    if last_error:
        notice = _render_error(last_error)
    else:
        if not loading:
            _fetcher.start_fetch()
        notice = '<div class="welcome-empty">正在加载更新日志…</div>'
    previous = state.get("previous")
    return notice + (_render_body(previous) if previous else "")


def _render_error(msg: str) -> str:
    return (
        "<style>"
        ".cl-status{display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:12px 14px;"
        "border-radius:12px;background:var(--accent-soft);border:1px solid var(--accent-border-weak)}"
        ".cl-status span{flex:1 1 190px;line-height:1.55}"
        ".cl-status .cl-retry{font:inherit;color:var(--accent-text);background:transparent;"
        "cursor:pointer;border:1px solid currentColor;border-radius:8px;padding:5px 12px}"
        ".cl-status .cl-retry:hover,.cl-status .cl-retry:focus-visible{background:var(--accent-soft-strong)}"
        ".cl-status .cl-retry:focus-visible{outline:2px solid currentColor;outline-offset:2px}"
        ".cl-status .cl-retry:active{background:var(--accent-border-weak)}"
        "html:not([data-reduce-motion]) .cl-status .cl-retry{transition:background-color 120ms ease-out}"
        "@media(prefers-reduced-motion:reduce){.cl-status .cl-retry{transition:none!important}}"
        "</style>"
        f'<div class="cl-status" role="status"><span>{escape(msg)}</span>'
        f'<button type="button" class="cl-retry context-tag" data-type="{RETRY_ACTION}" '
        'data-content="retry">重新加载</button></div>'
    )


def _render_body(releases: list) -> str:
    """左列版本列表 + 右列描述（CSS-only 切换）

    为什么不用 <script>：主程序 viewer 经 updateContent() 以 innerHTML 注入本插件
    返回的 HTML 片段，HTML5 标准下 innerHTML 注入的 <script> 不会执行（2026-09-06
    版本点击无反应的根因）。改用 radio + :checked 兄弟选择器纯 CSS 切换：

    - radio 作为 .changelog-shell 的前置兄弟节点，供 ``#cl-rN:checked ~`` 联动
    - <label for=cl-rN> 点击切换 checked（浏览器原生行为，无需 JS）
    - 高亮 / 详情显示规则按版本数动态生成（≤20 条）
    """
    items = []
    bodies = []
    radios = []
    css_rules = []
    shown = releases[:20]
    for i, r in enumerate(shown):
        tag = escape(r.get("tag_name") or r.get("name") or f"v{i + 1}")
        date = escape((r.get("published_at") or "")[:10])
        date_html = f'<div class="ver-date">{date}</div>' if date else ""
        body_html = r.get("body_html") or "<em>无更新说明</em>"
        checked = " checked" if i == 0 else ""
        radios.append(f'<input type="radio" name="cl-radio" id="cl-r{i}" class="cl-radio"{checked}>')
        items.append(
            f'<li class="changelog-version">'
            f'<label for="cl-r{i}" title="{tag}">'
            f'<div class="ver-tag">{tag}</div>'
            f"{date_html}</label></li>"
        )
        bodies.append(
            f'<div class="changelog-body cl-b{i}" role="region" aria-label="{tag}" tabindex="0">{body_html}</div>'
        )
        css_rules.append(
            f'#cl-r{i}:checked ~ .changelog-versions label[for="cl-r{i}"] '
            "{ background: var(--accent-soft-strong); color: var(--accent-text); }"
        )
        css_rules.append(
            f'#cl-r{i}:checked ~ .changelog-versions label[for="cl-r{i}"]::before '
            "{ transform: scaleY(1); opacity: 1; }"
        )
        css_rules.append(
            f'#cl-r{i}:focus-visible ~ .changelog-versions label[for="cl-r{i}"] '
            "{ outline: 2px solid var(--accent-text); outline-offset: -2px; }"
        )
        css_rules.append(f"#cl-r{i}:checked ~ .changelog-detail .cl-b{i} {{ display: block; }}")

    return (
        f"<style>{_CHANGELOG_CSS}" + "\n" + "\n".join(css_rules) + "</style>"
        '<div class="changelog-shell" role="group" aria-label="更新日志">'
        f"{''.join(radios)}"
        f'<ul class="changelog-versions">{"".join(items)}</ul>'
        f'<div class="changelog-detail">{"".join(bodies)}</div>'
        "</div>"
    )


# ── 内嵌 CSS：复用主程序 viewer 的 :root CSS 变量（--accent-*）────────────
# 版本切换纯 CSS：.cl-bN 默认隐藏，由动态生成的 :checked 规则控制显示（见 _render_body）
_CHANGELOG_CSS = f"""
.changelog-shell {{
    position: relative;
    display: flex;
    gap: 16px;
    margin-top: 6px;
    align-items: flex-start;
}}
/* 保留原生单选组的键盘焦点，指示线和焦点环绘制在对应的版本标签上。 */
.changelog-shell .cl-radio {{
    position: absolute;
    width: 1px;
    height: 1px;
    margin: 0;
    opacity: 0;
    pointer-events: none;
}}
.changelog-shell .changelog-versions {{
    list-style: none;
    padding: 0 8px 0 0;
    margin: 0;
    flex: 0 0 132px;
    min-width: 0;
    border-right: 1px solid var(--border);
    overflow: auto;
    max-height: 360px;
}}
.changelog-versions .changelog-version {{
    margin: 0;
    padding: 0;
}}
.changelog-version + .changelog-version {{ margin-top: 3px; }}
.changelog-version label {{
    display: block;
    position: relative;
    color: var(--text-secondary);
    padding: 8px 12px;
    cursor: pointer;
    border-radius: 8px;
}}
.changelog-version label::before {{
    content: "";
    position: absolute;
    left: 3px;
    top: 50%;
    margin-top: -8px;
    height: 16px;
    width: 3px;
    border-radius: 2px;
    background: var(--accent-text);
    transform: scaleY(.35);
    opacity: 0;
}}
.changelog-version label:hover {{
    background: var(--accent-soft);
    color: var(--text);
}}
html:not([data-reduce-motion]) .changelog-version label {{
    transition: background-color 120ms ease-out, color 120ms ease-out;
}}
html:not([data-reduce-motion]) .changelog-version label::before {{
    transition: transform 120ms ease-out, opacity 120ms ease-out;
}}
@media (prefers-reduced-motion: reduce) {{
    .changelog-version label, .changelog-version label::before {{ transition: none !important; }}
}}
.changelog-version .ver-tag {{
    font-weight: 600;
    font-size: {_TAG_FONT_PX}px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}}
.changelog-version .ver-date {{
    font-size: {_TINY_FONT_PX}px;
    color: var(--text-secondary);
    margin-top: 2px;
}}
.changelog-detail {{
    flex: 1;
    min-width: 0;
    overflow-wrap: anywhere;
}}
/* 每个版本独立滚动，读到中途切换时不把下一版的开头卷出可视区。 */
.changelog-body {{
    display: none;
    max-height: 360px;
    overflow: auto;
    padding: 4px 4px 4px 0;
}}
.changelog-body:focus-visible {{
    outline: 2px solid var(--accent-text);
    outline-offset: -2px;
    border-radius: 6px;
}}
.changelog-body > :first-child {{ margin-top: 0; }}
.changelog-body > :last-child {{ margin-bottom: 0; }}
.changelog-body h1, .changelog-body h2, .changelog-body h3 {{
    color: var(--accent-text);
    margin-top: 0;
}}
.changelog-body img {{ max-width: 100%; }}
@media (max-width: 460px) {{
    .changelog-shell {{ flex-direction: column; align-items: stretch; gap: 8px; }}
    .changelog-shell .changelog-versions {{
        display: flex;
        flex: none;
        gap: 4px;
        padding: 0;
        border: 0;
        overflow-x: auto;
    }}
    .changelog-versions .changelog-version {{ flex: 0 0 112px; min-width: 0; margin: 0; }}
    .changelog-detail {{ flex: none; }}
}}
"""
