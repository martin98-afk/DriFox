# -*- coding: utf-8 -*-
"""子代理会话正文渲染：把日志条转成正常会话的块渲染 HTML。

只复用主程序的块渲染纯函数（markdown / 代码高亮 / 折叠工具卡 / 思考卡），
不接管会话卡的导览栏、轮询与控制条。输出 HTML 片段供 session_card 的
``_format_content_full`` 嵌入；配套 CSS 与折叠交互脚本由本模块一并提供。
"""

from __future__ import annotations

import json
from typing import Any, Dict, Tuple

from app.utils.theme_manager import theme_manager
from app.widgets.card_render_core import get_pygments_css
from app.widgets.render.blocks import RenderCtx
from app.widgets.render.message_render import render_message


def _log_to_block(log_type: str, content: str, log: Dict[str, Any]) -> Dict[str, Any] | None:
    """一条子代理日志 → 标准内容块；无法映射的进度日志返回 None。"""
    if log_type == "ai_response":
        return {"type": "text", "text": str(content or "")}
    if log_type == "thinking":
        return {"type": "reasoning", "content": str(content or "")}
    if log_type in ("tool_call", "tool_result", "tool_error"):
        name = str(content or "工具")
        if log_type == "tool_call":
            return {
                "type": "tool_result",
                "name": name,
                "arguments": log.get("args") or {},
                "result": "",
                "success": True,
            }
        success = bool(log.get("success", True)) and log_type != "tool_error"
        result = str(log.get("result", "") or content or "")
        return {
            "type": "tool_result",
            "name": name,
            "arguments": {},
            "result": result,
            "success": success,
        }
    return None


def render_log_block(log_type: str, content: str, log: Dict[str, Any]) -> Tuple[str, bool]:
    """按正常会话块渲染器渲染一条日志。

    Returns:
        (html, is_block)：``is_block=False`` 表示这是进度类日志，仍按原纯文本渲染。
    """
    block = _log_to_block(log_type, content, log)
    if block is None:
        return "", False
    ctx = RenderCtx(streaming=False, compact=False)
    result = render_message([block], ctx)
    html = "".join(it.html for it in (*result.content, *result.tool))
    return html, True


# 主程序骨架中与块 HTML 对应的样式子集（代码容器、折叠框、思考卡、工具卡）。
# 子代理会话卡是独立 WebView，拿不到骨架 CSS，这里只取块渲染实际依赖的部分。
RENDER_CSS = """
/* 块渲染产物在会话卡独立 WebView 里没有主程序骨架 CSS，折叠 body 必须默认收起 */
.cm-collapsible__body { height: 0; opacity: 0; overflow: hidden; transition: height 200ms ease, opacity 180ms ease; }
.cm-collapsible[data-expanded="true"] > .cm-collapsible__body { height: auto; opacity: 1; }
.cm-collapsible__chevron {
    flex: 0 0 auto; width: 6px; height: 6px; border-right: 1.5px solid currentColor;
    border-bottom: 1.5px solid currentColor; transform: rotate(45deg);
    transform-origin: center; transition: transform 180ms ease; margin-left: 2px; opacity: .85;
}
.cm-collapsible[data-expanded="true"] > .cm-collapsible__summary .cm-collapsible__chevron { transform: rotate(225deg); }

.log-block .code-container {
    display: flex; overflow-x: auto; overflow-y: hidden; background: transparent;
    font-family: var(--mono-font); font-size: var(--code-font-size); line-height: 1.5;
    padding: 0 10px 8px 0; margin: 0;
}
.log-block .line-numbers {
    flex: 0 0 auto; text-align: right; padding-right: 12px; color: var(--text-muted);
    border-right: 1px solid var(--border); user-select: none; white-space: pre; min-width: 32px;
}
.log-block .code-content { flex: 1; overflow-x: auto; overflow-y: hidden; padding-left: 12px; }
.log-block .code-content pre {
    margin: 0 !important; white-space: pre; background: transparent !important;
    font-family: var(--mono-font) !important; font-size: var(--code-font-size) !important;
    line-height: 1.5 !important;
}
.log-block .cm-collapsible { overflow: hidden; contain: layout paint style; }
.log-block .cm-collapsible__summary {
    width: 100%; display: flex; align-items: center; gap: 6px; background: transparent;
    border: none; text-align: left; cursor: pointer; outline: none;
}
.log-block .cm-collapsible__chevron {
    flex: 0 0 auto; width: 6px; height: 6px; border-right: 1.5px solid currentColor;
    border-bottom: 1.5px solid currentColor; transform: rotate(45deg);
    transform-origin: center; transition: transform 180ms ease; margin-left: 2px; opacity: .85;
}
.log-block .cm-collapsible[data-expanded="true"] .cm-collapsible__chevron { transform: rotate(225deg); }
.log-block .cm-collapsible__body { height: 0; opacity: 0; overflow: hidden; transition: height 200ms ease, opacity 180ms ease; }
.log-block .cm-collapsible[data-expanded="true"] .cm-collapsible__body { height: auto; opacity: 1; }
.log-block .ci { display: inline-block; width: 22px; height: 22px; background: transparent center / contain no-repeat; }
.log-block .ci-think { background-image: var(--dfx-icon-think); vertical-align: middle; }
.log-block .think-block__summary { color: var(--text-secondary); font-weight: 600; }
.log-block .tool-block__summary { color: var(--accent); font-weight: 600; }
.log-block .tool-result-title { font-weight: 600; }
.log-block .tool-result-meta { display: inline-flex; align-items: center; gap: 8px; min-width: 0; }
.log-block .tool-result-labels { display: flex; flex-direction: column; min-width: 0; }
.log-block .tool-result-icon { display: inline-flex; align-items: center; }
.log-block .tool-expanded-content { padding: 0 0 2px; overflow: hidden; }
.log-block .tool-body-heading {
    display: flex; align-items: center; gap: 8px; min-height: 26px; padding: 5px 12px 3px;
    color: var(--text-muted); font-size: 11px; font-weight: 600;
}
.log-block .tool-result-table { width: 100%; border-collapse: collapse; }
.log-block .table-scroll-wrapper { overflow-x: auto; }
.log-block .code-btn { display: inline-flex; align-items: center; justify-content: center; cursor: pointer; }
.log-block .code-btn:hover { background: rgba(255,255,255,0.08); }
.log-block p { margin: 6px 0; }
.log-block h1, .log-block h2, .log-block h3 { margin: 10px 0 6px; line-height: 1.4; }
.log-block ul, .log-block ol { margin: 6px 0; padding-left: 24px; }
.log-block pre { margin: 6px 0; padding: 8px 12px; overflow-x: auto; background: rgba(0,0,0,0.06); border-radius: 6px; }
"""

# 折叠框展开/收起 + 代码复制按钮的最小交互；主程序骨架的对应脚本依赖完整模板。
RENDER_JS = """
(function() {
    'use strict';
    document.addEventListener('click', function(e) {
        var copyBtn = e.target.closest && e.target.closest('.code-btn[data-copy]');
        if (copyBtn && navigator.clipboard) {
            try {
                navigator.clipboard.writeText(decodeURIComponent(escape(atob(copyBtn.getAttribute('data-copy')))));
            } catch (_) {}
            return;
        }
        var summary = e.target.closest && e.target.closest('.cm-collapsible__summary');
        if (!summary) return;
        var block = summary.closest('.cm-collapsible');
        if (!block) return;
        var expanded = block.getAttribute('data-expanded') !== 'true';
        block.setAttribute('data-expanded', String(expanded));
        summary.setAttribute('aria-expanded', String(expanded));
    });
});
"""


def render_css_vars(icon_think: str = "") -> str:
    """给 :root 补图标变量；不依赖主程序骨架。"""
    return f"--dfx-icon-think: {icon_think};" if icon_think else ""


def highlight_css() -> str:
    """与正常会话同款的高亮配色，按当前明暗主题取 dracula/friendly。"""
    try:
        return get_pygments_css("friendly" if theme_manager.is_light_theme() else "dracula")
    except Exception:
        return ""


def render_js_literal() -> str:
    """把 RENDER_JS 序列化为可内联进 <script> 的安全字面量。"""
    return json.dumps(RENDER_JS)
