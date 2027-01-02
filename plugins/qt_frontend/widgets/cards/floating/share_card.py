"""分享当前会话。选择轮次并预览，支持文本复制、本地导出与临时网页发布。"""

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cached_property, partial
from pathlib import Path
from typing import Any, Dict, List

import markdown
from PyQt5 import sip
from PyQt5.QtCore import QItemSelectionModel, QPoint, QSize, Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PyQt5.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
)

from ....dependencies import base_events, base_paths, engine_messages, event_bus
from ....qt.controls import CheckBox
from ....qt.dialogs import MaskDialogBase
from ....qt.info_bar import InfoBar, InfoBarPosition
from ....utils.app_icon import AppIcon
from ....utils.appearance import get_font_family_css
from ....utils.design_tokens import (
    Colors,
    current_theme,
    font_size_css,
    get_unified_scrollbar_style,
    qcolor_from_token,
    readable_text_on,
)
from ....utils.scroll_tuning import install_fast_wheel
from ....utils.theme_manager import theme_manager
from ...elided_label import _ElidedLabel
from ...rounded_menu import ActionMenu
from .share_picker import ShareCover, TurnDelegate, TurnModel


# ── 导出工具函数 ──────────────────────────────────────────────────


def _format_timestamp(msg: Dict[str, Any]) -> str:
    ts = msg.get("timestamp", "")
    if ts:
        try:
            dt = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")
            return dt.strftime("%m-%d %H:%M")
        except ValueError, TypeError:
            return str(ts)
    return ""


def _content_to_plain(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        texts = []
        for block in content:
            if isinstance(block, dict):
                t = block.get("type", "text")
                if t == "text":
                    texts.append(str(block.get("text", "")))
                elif t in ("image_url", "input_image", "image", "image_ref"):
                    texts.append("[图片]")
                elif t == "reasoning":
                    texts.append(f"【思考过程】\n{block.get('content') or block.get('text') or ''}")
                elif t == "tool_result":
                    texts.append(
                        f"[工具: {block.get('name', 'tool')}] {str(block.get('result') or block.get('content') or '')}"
                    )
                else:
                    texts.append(str(block.get("text", block.get("content", ""))))
            else:
                texts.append(str(block))
        return "\n\n".join(t.strip() for t in texts if t.strip())
    return str(content)


def _ensure_content_blocks(content: Any) -> List[Dict]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return content
    return [{"type": "text", "text": str(content)}]


def _readable(messages):
    """与对话窗口使用同一隐藏规则，完整 JSON 归档仍保留原始记录。"""
    return (msg for msg in messages if not engine_messages.is_hook_message(msg))


def _get_session_title(messages: List[Dict]) -> str:
    for msg in _readable(messages):
        if msg.get("role") == "user":
            text = _content_to_plain(msg.get("content", ""))
            if text:
                return text[:40] + ("…" if len(text) > 40 else "")
    return "对话分享"


def _session_export_notice(record, message_count, title, fmt):
    """固定这次导出的来源，保存对话框和后台上传都可能跨越会话切换。"""
    return partial(
        event_bus().publish,
        base_events.EV_SESSION_EXPORTED,
        session_id=record.get("session_id", ""),
        project=record.get("project", ""),
        message_count=message_count,
        title=title,
        format=fmt,
    )


# ── Markdown 导出 ─────────────────────────────────────────────────


def _markdown_sections(messages: List[Dict], record: Dict | None):
    record = record or {}
    title = record.get("title") or _get_session_title(messages)
    lines = [f"# 对话分享 — {title}"]
    if record.get("project") or record.get("last_time"):
        meta_bits = []
        if record.get("project"):
            meta_bits.append(f"项目：{record['project']}")
        if record.get("last_time"):
            meta_bits.append(f"时间：{record['last_time']}")
        if record.get("message_count") is not None:
            meta_bits.append(f"共 {record['message_count']} 轮")
        lines.append("> " + "　".join(meta_bits))
    yield "\n\n".join(lines)
    for msg in _readable(messages):
        role = msg.get("role", "unknown")
        ts = _format_timestamp(msg)
        content = _content_to_plain(msg.get("content", ""))
        if role == "user":
            heading = f"## 👤 User  {(' — ' + ts) if ts else ''}"
        elif role == "assistant":
            heading = f"## 🤖 Assistant  {(' — ' + ts) if ts else ''}"
        elif role == "tool":
            name = msg.get("name", "tool")
            heading = f"## 🔧 Tool: {name}"
        elif role == "system":
            heading = f"## ⚙️ System  {(' — ' + ts) if ts else ''}"
        else:
            heading = f"## {role}"
        yield f"\n\n{heading}\n\n"
        yield content
        yield "\n\n---"


def _export_markdown(messages: List[Dict], record: Dict = None) -> str:
    return "".join(_markdown_sections(messages, record)).strip()


# ── JSON 导出 ──────────────────────────────────────────────────────


def _export_json(record: Dict) -> str:
    """导出与归档（archive）一致的完整 session 记录（含全部元信息），而非仅消息列表"""
    return json.dumps(record, ensure_ascii=False, indent=2)


# ── HTML 导出 ──────────────────────────────────────────────────────


def _escape_html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _md_to_html(text: str) -> str:
    """用与 in-app 一致的 markdown 扩展渲染正文（含语法高亮）"""
    try:
        md = markdown.Markdown(
            extensions=["fenced_code", "codehilite", "nl2br", "tables"],
            extension_configs={
                "codehilite": {
                    "noclasses": True,
                    "pygments_style": _pygments_style_for_theme(),
                    "guess_lang": False,
                }
            },
        )
        return md.convert(text or "")
    except Exception:
        return f"<p>{_escape_html(text or '')}</p>"


def _pygments_style_for_theme() -> str:
    """按当前主题明暗选 pygments 高亮配色（与 in-app 保持同一对）"""
    try:
        from ....utils.theme_manager import theme_manager

        return "friendly" if theme_manager.is_light_theme() else "dracula"
    except Exception:
        return "dracula"


def _role_meta(role: str, msg: Dict) -> tuple:
    if role == "user":
        return "👤", "User", "avatar-user"
    if role == "assistant":
        return "🤖", "Assistant", "avatar-assistant"
    if role == "tool":
        name = msg.get("name", "tool")
        return "🔧", f"Tool · {name}", "avatar-tool"
    if role == "system":
        return "⚙️", "System", "avatar-system"
    return "💬", role, "avatar-other"


def _message_snippet(msg: Dict, limit: int = 28) -> str:
    """左侧导航用：取消息首段纯文本作为预览摘要"""
    text = _content_to_plain(msg.get("content", "")).replace("\n", " ").strip()
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[:limit] + "…"
    return text or "（空消息）"


def _render_message_body(blocks: List[Dict]) -> str:
    parts = []
    for block in blocks:
        if not isinstance(block, dict):
            parts.append(f'<div class="md">{_md_to_html(_escape_html(str(block)))}</div>')
            continue
        bt = block.get("type", "text")
        if bt == "text":
            parts.append(f'<div class="md">{_md_to_html(block.get("text", ""))}</div>')
        elif bt == "reasoning":
            content = block.get("content", "") or block.get("text", "")
            parts.append(
                '<details class="reasoning" open>'
                "<summary>💭 思考过程</summary>"
                f'<div class="reasoning-body md">{_md_to_html(content)}</div>'
                "</details>"
            )
        elif bt in ("image_url", "input_image", "image", "image_ref"):
            parts.append('<div class="image-block">🖼️ 图片内容</div>')
        elif bt == "tool_result":
            name = block.get("name", "tool")
            result = block.get("result", "") or block.get("content", "")
            parts.append(
                '<div class="tool-block">'
                f'<div class="tool-head">🔧 工具调用 · {_escape_html(name)}</div>'
                f'<div class="tool-body md">{_md_to_html(str(result))}</div>'
                "</div>"
            )
        else:
            parts.append(f'<div class="md">{_md_to_html(str(block.get("text", block.get("content", ""))))}</div>')
    return "".join(parts)


def _render_message_card(msg: Dict, index: int) -> str:
    role = msg.get("role", "unknown")
    ts = _format_timestamp(msg)
    blocks = _ensure_content_blocks(msg.get("content", ""))
    body = _render_message_body(blocks)
    icon, label, avatar_cls = _role_meta(role, msg)
    ts_html = f'<span class="ts">{_escape_html(ts)}</span>' if ts else ""
    return (
        f'<div class="msg-card msg-{role}" id="msg-{index}">'
        f'<div class="msg-head">'
        f'<div class="avatar {avatar_cls}">{icon}</div>'
        f'<div class="role-name">{_escape_html(label)}</div>'
        f"{ts_html}"
        f"</div>"
        f'<div class="msg-body">{body}</div>'
        f"</div>"
    )


def _export_html(messages: List[Dict], record: Dict = None) -> str:
    record = record or {}
    messages = list(_readable(messages))
    title = _escape_html(record.get("title") or _get_session_title(messages))

    # ── 主题色（与 in-app 消息卡片一致）──
    theme = current_theme()

    def _pick(key: str, fallback: str) -> str:
        v = theme.get(key)
        return str(v) if v else fallback

    c = {
        "panel": _pick("card_bg_solid", "rgba(33, 33, 38, 0.96)"),
        "panel_soft": _pick("content_bg", "#2a2a2e"),
        "border": _pick("border", "#3d3d3d"),
        "border_strong": _pick("border_accent", "#f59e0b"),
        "text": _pick("text_primary", "#ffffff"),
        "text_secondary": _pick("text_secondary", "rgba(255, 255, 255, 0.5)"),
        "text_muted": _pick("text_muted", "#888888"),
        "accent": _pick("accent", "#66c6ff"),
        "accent_warm": _pick("accent_warm", "#f59e0b"),
        # 角色配色（对齐 in-app 用户卡 / 助手卡）
        "user_bg": _pick("user_card_bg", "rgba(102, 198, 255, 0.10)"),
        "user_accent": _pick("user_card_accent", "#66c6ff"),
        "assistant_bg": _pick("assistant_card_bg", "rgba(245, 158, 11, 0.08)"),
        "assistant_accent": _pick("assistant_card_accent", "#f59e0b"),
        # 工具 / 状态色
        "tool_accent": _pick("syntax_step", "#5fd18c"),
        "tool_color": _pick("syntax_tool", "#b45309"),
        # 代码块
        "code_bg": _pick("card_bg_dim", "rgba(255, 255, 255, 0.04)"),
        "inline_code_bg": _pick("hover_bg", "rgba(102, 198, 255, 0.12)"),
        "inline_code_fg": _pick("tag_accent_text", "#9bddff"),
        # 分隔与引用
        "divider": _pick("divider_color", "rgba(255, 255, 255, 0.08)"),
        "quote_fg": _pick("text_muted", "#888888"),
    }
    win = {}
    try:
        win = theme_manager.get_current_theme().get("window", {})
    except Exception:
        win = {}
    grad_start = win.get("gradient_start", "rgba(10, 14, 22, 255)")
    grad_end = win.get("gradient_end", "rgba(15, 20, 30, 255)")
    page_bg = f"linear-gradient(135deg, {grad_start} 0%, {grad_end} 100%)"

    # ── 会话元信息头部 ──
    meta_chips = []
    if record.get("project"):
        meta_chips.append(("项目", str(record["project"])))
    if record.get("last_time"):
        meta_chips.append(("时间", str(record["last_time"])))
    if record.get("message_count") is not None:
        meta_chips.append(("消息", f"{record['message_count']} 轮"))
    model_name = next((m.get("model_name") for m in messages if m.get("model_name")), None)
    if model_name:
        meta_chips.append(("模型", str(model_name)))
    chips_html = "".join(
        f'<span class="chip"><span class="chip-k">{_escape_html(k)}</span>{_escape_html(v)}</span>'
        for k, v in meta_chips
    )
    header_html = (
        f'<div class="session-header">'
        f'<h1 class="session-title">{title}</h1>'
        f'<div class="session-meta">{chips_html}</div>'
        f"</div>"
    )

    cards_html = "".join(_render_message_card(m, i) for i, m in enumerate(messages))

    # ── 左侧导航栏 ──
    nav_items = []
    for i, m in enumerate(messages):
        role = m.get("role", "unknown")
        icon, label, _ = _role_meta(role, m)
        snip = _escape_html(_message_snippet(m))
        nav_items.append(
            f'<a class="nav-item nav-{role}" href="#msg-{i}" data-target="msg-{i}">'
            f'<span class="nav-icon">{icon}</span>'
            f'<span class="nav-text">'
            f'<span class="nav-role">{_escape_html(label)}</span>'
            f'<span class="nav-snip">{snip}</span>'
            f"</span>"
            f"</a>"
        )
    nav_html = "".join(nav_items)
    msg_count = len(messages)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title}</title>
<style>
:root {{
    --panel: {c["panel"]};
    --panel-soft: {c["panel_soft"]};
    --border: {c["border"]};
    --border-strong: {c["border_strong"]};
    --text: {c["text"]};
    --text-secondary: {c["text_secondary"]};
    --text-muted: {c["text_muted"]};
    --accent: {c["accent"]};
    --accent-warm: {c["accent_warm"]};
    --user-bg: {c["user_bg"]};
    --user-accent: {c["user_accent"]};
    --assistant-bg: {c["assistant_bg"]};
    --assistant-accent: {c["assistant_accent"]};
    --tool-accent: {c["tool_accent"]};
    --tool-color: {c["tool_color"]};
    --code-bg: {c["code_bg"]};
    --inline-code-bg: {c["inline_code_bg"]};
    --inline-code-fg: {c["inline_code_fg"]};
    --divider: {c["divider"]};
    --quote-fg: {c["quote_fg"]};
}}
* {{ margin: 0; padding: 0; box-sizing: border-box; }}
html {{ scroll-behavior: smooth; }}
body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", "Hiragino Sans GB", Roboto, sans-serif;
    background: {page_bg};
    background-attachment: fixed;
    color: var(--text);
    line-height: 1.7;
    -webkit-font-smoothing: antialiased;
}}
.container {{ max-width: 1180px; margin: 0 auto; padding: 32px 20px 72px; }}

/* ── 整体布局：左导航 + 右正文 ── */
.layout {{ display: flex; gap: 24px; align-items: flex-start; }}
.sidebar {{
    width: 262px;
    flex-shrink: 0;
    position: sticky;
    top: 20px;
    max-height: calc(100vh - 40px);
    overflow-y: auto;
    overscroll-behavior: contain;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 12px 8px;
    scrollbar-width: thin;
}}
.sidebar::-webkit-scrollbar {{ width: 6px; }}
.sidebar::-webkit-scrollbar-thumb {{ background: var(--border); border-radius: 3px; }}
.sidebar-title {{
    font-size: 12px;
    font-weight: 700;
    color: var(--text-muted);
    letter-spacing: .06em;
    text-transform: uppercase;
    padding: 4px 10px 8px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}}
.sidebar-count {{ color: var(--accent); font-weight: 600; }}
.nav-item {{
    display: flex;
    align-items: center;
    gap: 9px;
    padding: 7px 10px;
    border-radius: 8px;
    text-decoration: none;
    color: var(--text-secondary);
    transition: background .12s ease, color .12s ease;
    border-left: 2px solid transparent;
}}
.nav-item:hover {{ background: var(--code-bg); color: var(--text); }}
.nav-item.active {{
    background: var(--inline-code-bg);
    color: var(--text);
    border-left-color: var(--accent);
}}
.nav-icon {{
    width: 22px; height: 22px; border-radius: 50%;
    display: flex; align-items: center; justify-content: center;
    font-size: 11px; flex-shrink: 0;
    background: var(--code-bg);
}}
.nav-item.nav-user .nav-icon {{ background: var(--user-bg); }}
.nav-item.nav-assistant .nav-icon {{ background: var(--assistant-bg); }}
.nav-item.nav-tool .nav-icon {{ background: var(--code-bg); }}
.nav-item.nav-system .nav-icon {{ background: var(--code-bg); }}
.nav-text {{ display: flex; flex-direction: column; min-width: 0; line-height: 1.25; }}
.nav-role {{ font-size: 13px; font-weight: 600; white-space: nowrap; }}
.nav-snip {{
    font-size: 11px; color: var(--text-muted);
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 170px;
}}
.main {{ flex: 1; min-width: 0; }}

/* ── 会话头部 ── */
.session-header {{ margin-bottom: 22px; padding-bottom: 16px; border-bottom: 1px solid var(--border); }}
.session-title {{ font-size: 22px; font-weight: 700; color: var(--text); letter-spacing: .01em; }}
.session-meta {{ margin-top: 10px; display: flex; flex-wrap: wrap; gap: 8px; }}
.chip {{
    display: inline-flex; align-items: center; gap: 6px;
    background: var(--code-bg);
    border: 1px solid var(--border);
    border-radius: 999px;
    padding: 3px 12px;
    font-size: 12px;
    color: var(--text-secondary);
}}
.chip-k {{ color: var(--text-muted); }}

/* ── 窄屏：导航贴顶常驻，转为横向滚动条 ──
   原实现把 .sidebar 置为 position: static，滚动越过它之后导航永久消失、
   正文撑满全宽（用户感知为"消息突然占满屏幕、左边列表没了"）。
   改为 sticky 贴顶 + 横向滚动，任何滚动位置都能看到并跳转。 */
@media (max-width: 760px) {{
    .layout {{ flex-direction: column; gap: 14px; align-items: stretch; }}
    .main {{ width: 100%; }}
    .sidebar {{
        width: 100%;
        position: sticky;
        top: 0;
        z-index: 10;
        max-height: none;
        padding: 8px;
        display: block;
        border-radius: 0 0 10px 10px;
        box-shadow: 0 2px 8px rgba(0, 0, 0, 0.10);
    }}
    .sidebar-title {{ display: none; }}
    .sidebar-nav {{
        display: flex;
        flex-direction: row;
        gap: 6px;
        overflow-x: auto;
        overflow-y: hidden;
        scrollbar-width: thin;
    }}
    .nav-item {{
        flex: 0 0 auto;
        border-left: none;
        border-bottom: 2px solid transparent;
        padding: 6px 10px;
        max-width: 150px;
    }}
    .nav-item.active {{ border-left-color: transparent; border-bottom-color: var(--accent); }}
    .nav-text {{ flex-direction: row; align-items: center; gap: 6px; }}
    .nav-snip {{ display: none; }}
    .nav-role {{ font-size: 12px; max-width: 92px; overflow: hidden; text-overflow: ellipsis; }}
}}

/* ── 消息卡片（对齐 in-app CardWidget）── */
.msg-card {{
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    padding: 14px 18px;
    margin-bottom: 14px;
    box-shadow: 0 1px 3px rgba(0, 0, 0, 0.06);
}}
.msg-card.msg-user {{ background: var(--user-bg); border-left: 3px solid var(--user-accent); }}
.msg-card.msg-assistant {{ background: var(--assistant-bg); border-left: 3px solid var(--assistant-accent); }}
.msg-card.msg-tool {{ border-left: 3px solid var(--tool-accent); }}
.msg-card.msg-system {{ border-left: 3px solid var(--text-muted); }}
.msg-head {{ display: flex; align-items: center; gap: 10px; margin-bottom: 8px; }}
.avatar {{
    width: 28px; height: 28px; border-radius: 50%;
    display: flex; align-items: center; justify-content: center;
    font-size: 14px; flex-shrink: 0;
    background: var(--code-bg);
}}
.avatar-user {{ background: var(--user-bg); }}
.avatar-assistant {{ background: var(--assistant-bg); }}
.avatar-tool {{ background: var(--code-bg); }}
.avatar-system {{ background: var(--code-bg); }}
.avatar-other {{ background: var(--code-bg); }}
.role-name {{ font-weight: 600; color: var(--text); font-size: 14px; }}
.ts {{ color: var(--text-muted); font-size: 12px; margin-left: auto; }}

/* ── markdown 正文 ── */
.msg-body .md > :first-child {{ margin-top: 0; }}
.msg-body .md > :last-child {{ margin-bottom: 0; }}
.msg-body p {{ margin: 8px 0; color: var(--text-secondary); }}
.msg-body h1, .msg-body h2, .msg-body h3, .msg-body h4 {{ color: var(--text); font-weight: 700; margin: 14px 0 8px; }}
.msg-body h1 {{ font-size: 1.35em; }}
.msg-body h2 {{ font-size: 1.2em; }}
.msg-body h3 {{ font-size: 1.08em; }}
.msg-body a {{ color: var(--accent); text-decoration: none; }}
.msg-body a:hover {{ text-decoration: underline; }}
.msg-body ul, .msg-body ol {{ margin: 8px 0; padding-left: 24px; }}
.msg-body li {{ margin: 4px 0; color: var(--text-secondary); }}
.msg-body strong {{ color: var(--text); font-weight: 600; }}
.msg-body em {{ color: var(--text-secondary); font-style: italic; }}
.msg-body code {{
    background: var(--inline-code-bg);
    color: var(--inline-code-fg);
    padding: 2px 6px;
    border-radius: 5px;
    font-family: "SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace;
    font-size: 0.88em;
}}
.msg-body pre {{
    background: var(--code-bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px 14px;
    overflow-x: auto;
    margin: 10px 0;
}}
.msg-body pre code {{
    background: transparent;
    color: var(--text-secondary);
    padding: 0;
    font-size: 0.85em;
    line-height: 1.5;
}}
/* pygments 高亮产物（codehilite）：保留行内颜色，去掉自带的背景与内边距 */
.msg-body .codehilite {{ background: transparent; margin: 0; }}
.msg-body .codehilite pre {{ margin: 0; }}
.msg-body .codehilite pre span {{ background: transparent !important; }}
.msg-body blockquote {{
    border-left: 3px solid var(--border-strong);
    margin: 10px 0;
    padding: 4px 14px;
    color: var(--quote-fg);
}}
.msg-body hr {{ border: none; border-top: 1px solid var(--divider); margin: 14px 0; }}
.msg-body table {{
    width: 100%;
    border-collapse: collapse;
    margin: 10px 0;
    font-size: 0.92em;
    border: 1px solid var(--border);
    border-radius: 10px;
    overflow: hidden;
}}
.msg-body th {{
    background: var(--code-bg);
    padding: 8px 12px;
    text-align: left;
    font-weight: 600;
    color: var(--text);
    border-bottom: 1px solid var(--border-strong);
}}
.msg-body td {{
    padding: 8px 12px;
    border-bottom: 1px solid var(--border);
    color: var(--text-secondary);
}}
.msg-body tr:nth-child(even) {{ background: var(--code-bg); }}

/* ── 思考过程 ── */
details.reasoning {{
    background: var(--code-bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 6px 12px;
    margin: 8px 0;
}}
details.reasoning summary {{ font-weight: 600; color: var(--text-muted); cursor: pointer; }}
.reasoning-body {{ margin-top: 6px; color: var(--text-muted); }}

/* ── 工具调用 ── */
.tool-block {{
    background: var(--code-bg);
    border: 1px solid var(--border);
    border-left: 3px solid var(--tool-accent);
    border-radius: 8px;
    padding: 8px 12px;
    margin: 8px 0;
}}
.tool-head {{ font-weight: 600; color: var(--tool-color); margin-bottom: 4px; font-size: 13px; }}
.tool-body {{ font-size: 0.92em; }}

/* ── 图片占位 ── */
.image-block {{
    display: inline-block;
    background: var(--code-bg);
    border: 1px dashed var(--border);
    border-radius: 8px;
    padding: 18px 26px;
    color: var(--text-muted);
}}
</style>
</head>
<body>
<div class="container">
<div class="layout">
<aside class="sidebar">
<div class="sidebar-title">对话导航 · <span class="sidebar-count">{msg_count} 条</span></div>
<nav class="sidebar-nav">
{nav_html}
</nav>
</aside>
<main class="main">
{header_html}
{cards_html}
</main>
</div>
</div>
<script>
(function() {{
    var items = Array.prototype.slice.call(document.querySelectorAll('.nav-item'));
    // 按 DOM 顺序建立条目列表，不依赖对象键顺序
    var entries = [];
    items.forEach(function(a) {{
        var id = a.getAttribute('data-target');
        var el = id ? document.getElementById(id) : null;
        if (el) entries.push({{ id: id, el: el, link: a }});
    }});
    if (!entries.length) return;

    var sidebar = document.querySelector('.sidebar');
    var current = null;

    function setActive(id) {{
        if (current === id) return;
        current = id;
        var link = null;
        entries.forEach(function(e) {{
            e.link.classList.remove('active');
            if (e.id === id) link = e.link;
        }});
        if (!link) return;
        link.classList.add('active');
        // 高亮项滚出侧栏可视区时，把侧栏滚到能看见它的位置
        // 宽屏侧栏是纵向列表（用 scrollTop），窄屏是横向条（用 scrollLeft）
        if (!sidebar) return;
        var linkTop = link.offsetTop;
        var linkBottom = linkTop + link.offsetHeight;
        var viewTop = sidebar.scrollTop;
        var viewBottom = viewTop + sidebar.clientHeight;
        if (linkTop < viewTop) {{
            sidebar.scrollTop = Math.max(0, linkTop - 8);
        }} else if (linkBottom > viewBottom) {{
            sidebar.scrollTop = linkBottom - sidebar.clientHeight + 8;
        }}
        var linkLeft = link.offsetLeft;
        var linkRight = linkLeft + link.offsetWidth;
        var viewLeft = sidebar.scrollLeft;
        var viewRight = viewLeft + sidebar.clientWidth;
        if (linkLeft < viewLeft) {{
            sidebar.scrollLeft = Math.max(0, linkLeft - 8);
        }} else if (linkRight > viewRight) {{
            sidebar.scrollLeft = linkRight - sidebar.clientWidth + 8;
        }}
    }}

    // 以视口上方 15% 处为基准线，取基准线上方最靠下的一条消息作为「当前读到」
    // 不用 IntersectionObserver：它只在元素跨越观察边界时回调，滚动中大量位置
    // 没有任何元素落在判定带内，高亮会停在旧值或跳变。
    function pickActive() {{
        var baseY = window.innerHeight * 0.15;
        var best = entries[0];
        for (var i = 0; i < entries.length; i++) {{
            if (entries[i].el.getBoundingClientRect().top <= baseY) best = entries[i];
        }}
        setActive(best.id);
    }}

    var ticking = false;
    window.addEventListener('scroll', function() {{
        if (ticking) return;
        ticking = true;
        window.requestAnimationFrame(function() {{
            ticking = false;
            pickActive();
        }});
    }}, {{ passive: true }});
    window.addEventListener('resize', pickActive, {{ passive: true }});
    pickActive();
}})();
</script>
</body>
</html>"""


@dataclass
class _Turn:
    messages: list[dict]

    @cached_property
    def summary(self):
        def snippet(message):
            content = message.get("content", "")
            if isinstance(content, list):
                content = [
                    b for b in content if not isinstance(b, dict) or b.get("type") not in ("reasoning", "tool_result")
                ]
            return " ".join(_content_to_plain(content)[:220].split())[:160]

        question = self.messages[0]
        answer = next(
            (snippet(m) for m in reversed(self.messages) if m.get("role") == "assistant" and m.get("content")), ""
        )
        if question.get("role") == "assistant":
            return "助手回复", answer
        return snippet(question) or "（空消息）", answer or "暂无回复"

    @property
    def time(self):
        return _format_timestamp(self.messages[0])[-5:]


def _turns(messages):
    turns = []
    for msg in _readable(messages):
        role = msg.get("role")
        if role not in ("user", "assistant", "tool"):
            continue
        if role == "user" or not turns:
            if role == "tool":
                continue
            turns.append(_Turn([]))
        turns[-1].messages.append(msg)
    return turns


def _share_messages(turns, details):
    """构造对外正文，避免把未选轮次、系统提示或原始记录元数据带进分享。"""
    for turn in turns:
        for msg in turn.messages:
            role = msg.get("role")
            if role == "tool" and not details:
                continue
            content = msg.get("content")
            if isinstance(content, list):
                content = [
                    dict(b) if isinstance(b, dict) else b
                    for b in content
                    if not isinstance(b, dict)
                    or b.get("type", "text") in ("text", "image_url", "input_image", "image", "image_ref")
                    or (details and b.get("type") in ("tool_result", "reasoning"))
                ]
            if details and role == "assistant" and (reasoning := msg.get("reasoning_content")):
                blocks = _ensure_content_blocks(content or "")
                if not any(isinstance(b, dict) and b.get("type") == "reasoning" for b in blocks):
                    content = [{"type": "reasoning", "content": reasoning}, *blocks]
            if content:
                yield {
                    "role": role,
                    "content": content,
                    "timestamp": msg.get("timestamp", ""),
                    "name": msg.get("name", "tool"),
                }


def _export_path(title, fmt):
    safe = "".join(c for c in title if c not in '<>:"/\\|?*' and c.isprintable())[:64].rstrip(". ") or "对话分享"
    folder = base_paths.get_app_data_dir() / "share" / "sessions"
    folder.mkdir(parents=True, exist_ok=True)
    ext = "md" if fmt == "markdown" else fmt
    return folder / f"{safe}_{datetime.now():%Y%m%d_%H%M%S_%f}.{ext}"


class ShareCardContent(MaskDialogBase):
    """整个窗口内的分享面板，只有明确点击发布才上传。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.layout().setSizeConstraint(QVBoxLayout.SetNoConstraint)
        self._record = {}
        self._record_provider = None
        self._publishing = False
        self._published = None
        self._revision = 0
        self._compact = False
        self._preview_record = None
        self.setWindowTitle("分享对话")
        self.setClosableOnMaskClicked(True)
        self.setMaskColor(QColor(4, 10, 22, 145))
        self._expiry = QTimer(self)
        self._expiry.setSingleShot(True)
        self._expiry.setTimerType(Qt.PreciseTimer)
        self._expiry.timeout.connect(self._expire_link)
        self.finished.connect(self._release_snapshot)
        self._setup_ui()
        self.refresh_style()
        self._fit()

    def _button(self, label, slot, name=""):
        button = QPushButton(label, self.widget)
        button.setObjectName(name)
        button.setCursor(Qt.PointingHandCursor)
        button.setAutoDefault(False)
        button.setIconSize(QSize(16, 16))
        button.clicked.connect(slot)
        return button

    def _setup_ui(self):
        layout = QVBoxLayout(self.widget)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        cover = ShareCover(self.widget)
        head = QVBoxLayout(cover)
        self._head = head
        head.setContentsMargins(22, 13, 16, 16)
        head.setSpacing(4)
        top = QHBoxLayout()
        top.addWidget(QLabel("分享对话", objectName="shareHeading"))
        top.addStretch()
        self._close = self._button("", self.reject, "closeShare")
        self._close.setAccessibleName("关闭分享")
        self._close.setFixedSize(28, 28)
        top.addWidget(self._close)
        head.addLayout(top)
        self._title = _ElidedLabel(elide_mode=Qt.ElideRight)
        head.addWidget(self._title)
        self._meta = _ElidedLabel(elide_mode=Qt.ElideRight)
        head.addWidget(self._meta)
        layout.addWidget(cover)

        body = self._body = QVBoxLayout()
        body.setContentsMargins(22, 12, 22, 20)
        body.setSpacing(10)
        layout.addLayout(body, 1)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(4)
        toolbar.setContentsMargins(14, 0, 0, 0)
        self._all = CheckBox("全选", self.widget)
        self._all.clicked.connect(self._toggle_all)
        toolbar.addWidget(self._all)
        toolbar.addStretch()
        self._last = self._button("仅最后一轮", self._select_last, "lastTurn")
        self._preview_toggle = self._button("预览", self._toggle_preview, "sharePreview")
        self._preview_toggle.setCheckable(True)
        toolbar.addWidget(self._last)
        toolbar.addSpacing(6)
        toolbar.addWidget(self._preview_toggle)
        body.addLayout(toolbar)

        self._pages = QStackedWidget(self.widget)
        self._list = QListView(self._pages)
        self._list.setAccessibleName("选择分享轮次")
        self._model = TurnModel(self)
        self._list.setModel(self._model)
        self._list.setEditTriggers(QListView.NoEditTriggers)
        self._list.setItemDelegate(TurnDelegate(self._list))
        self._list.setSelectionMode(QListView.MultiSelection)
        self._list.setUniformItemSizes(True)
        self._list.setMouseTracking(True)
        self._list.viewport().setCursor(Qt.PointingHandCursor)
        self._list.setVerticalScrollMode(QListView.ScrollPerPixel)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._list.selectionModel().selectionChanged.connect(self._selection_changed)
        self._pages.addWidget(self._list)
        self._preview_parts = None
        self._preview_content = QPlainTextEdit(self._pages)
        self._preview_content.setReadOnly(True)
        self._preview_content.setAccessibleName("分享正文预览")
        self._preview_content.verticalScrollBar().valueChanged.connect(self._more_preview)
        self._pages.addWidget(self._preview_content)
        for view in (self._list, self._preview_content):
            install_fast_wheel(view)
        body.addWidget(self._pages, 1)
        self._details = CheckBox("包含工具结果和思考过程")
        self._details.toggled.connect(self._selection_changed)
        body.addWidget(self._details, 0, Qt.AlignLeft)

        self._notice = QLabel()
        self._notice.setWordWrap(True)
        self._notice.setTextFormat(Qt.PlainText)
        body.addWidget(self._notice)
        result = QHBoxLayout()
        self._url = QLineEdit()
        self._url.setReadOnly(True)
        self._url.setAccessibleName("上次发布的链接")
        self._recopy = self._button("复制链接", self._copy_link)
        result.addWidget(self._url, 1)
        result.addWidget(self._recopy)
        body.addLayout(result)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self._copy_btn = self._button("复制文本", lambda: self._on_copy())
        self._copy_btn.setToolTip("复制所选对话的 Markdown 文本")
        self._save_btn = self._button("导出", self._export_menu)
        self._upload_btn = self._button("发布并复制链接", self._on_upload, "sharePrimary")
        self._upload_btn.setToolTip("将选中的对话发布到 EdgeOne，并复制有效期为 30 分钟的链接")
        actions.addWidget(self._copy_btn)
        actions.addWidget(self._save_btn)
        actions.addStretch()
        actions.addWidget(self._upload_btn)
        body.addLayout(actions)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()

    def _fit(self):
        width = min(616, max(300, self.width() - 28))
        for label in (self._title, self._meta):
            label.setMaximumWidth(width - (178 if width >= 432 else 62))
        short = self.height() < 520
        self._meta.setVisible(not short and bool(self._meta.text()))
        self._head.setContentsMargins(22, 6 if short else 13, 16, 8 if short else 16)
        self._body.setSpacing(6 if short else 10)
        self._body.setContentsMargins(
            16 if width < 405 else 22, 6 if short else 12, 16 if width < 405 else 22, 10 if short else 20
        )
        compact = width < 450
        self._copy_btn.setText("复制" if compact else "复制文本")
        self._compact = compact
        self._update_actions()
        self.widget.setFixedSize(width, min(618, max(290, self.height() - 36)))
        self.widget.layout().activate()

    def refresh_style(self):
        Colors.refresh()
        fg = readable_text_on(Colors.TEXT_ACCENT, Colors.BUTTON_TEXT_ON_ACCENT, min_ratio=4.5)
        self.widget.setStyleSheet(
            f"""
            #dialogPanel {{ background: {Colors.CARD_BG_SOLID}; border: 1px solid {Colors.BORDER}; border-radius: 18px; }}
            QLabel, QPushButton, QCheckBox, QLineEdit, QPlainTextEdit {{
                {get_font_family_css()} {font_size_css(13)} color: {Colors.TEXT_PRIMARY}; background: transparent;
            }}
            QLabel#shareHeading {{ color: #a4f5ea; font-weight: 600; }}
            QPushButton {{ padding: 9px 13px; border: 1px solid {Colors.BORDER}; border-radius: 9px; font-weight: 500; }}
            QPushButton#closeShare {{ background: rgba(255,255,255,0.10); border: none; padding: 0; border-radius: 14px; }}
            QPushButton#closeShare:hover {{ background: rgba(255,255,255,0.25); }}
            QPushButton:hover {{ background: {Colors.HOVER_BG_STRONG}; }}
            QPushButton:pressed {{ background: {Colors.SELECTED_BG}; }}
            QPushButton#sharePrimary {{ background: {Colors.TEXT_ACCENT}; color: {fg}; border-color: transparent;
                                        font-weight: 600; }}
            QPushButton#sharePrimary:hover {{ border-color: {fg}; }}
            QPushButton:focus {{ border-color: {Colors.BORDER_ACCENT}; }}
            QPushButton:disabled, QPushButton#sharePrimary:disabled {{ color: {Colors.TEXT_MUTED};
                                                                      background: {Colors.HOVER_BG}; }}
            QListView, QPlainTextEdit, QLineEdit {{ background: transparent; border: 1px solid {Colors.BORDER};
                                                     border-radius: 10px; padding: 2px; }}
            QPlainTextEdit, QLineEdit {{ padding: 8px; }}
        """
            + get_unified_scrollbar_style(5)
        )
        self._title.setStyleSheet(f"{font_size_css(21)} color: #f5fffe; font-weight: 600;")
        self._meta.setStyleSheet(f"{font_size_css(12)} color: #b7cfdc;")
        self._all.setStyleSheet("font-weight: 600; spacing: 9px;")
        light = theme_manager.is_light_theme()
        ink = "#096c6c" if light else "#86eee0"
        self._preview_ink = QColor(ink)
        self._preview_toggle.setIcon(
            (AppIcon.LEFT_ARROW if self._preview_toggle.isChecked() else AppIcon.VIEW).icon(color=self._preview_ink)
        )
        self._preview_toggle.setStyleSheet(f"""
            QPushButton {{ color: {ink}; background: rgba(26, 179, 161, 0.13); border-radius: 15px;
                           padding: 5px 13px; border: 1px solid transparent; font-weight: 600; }}
            QPushButton:hover, QPushButton:checked {{ background: rgba(26, 179, 161, 0.23); }}
            QPushButton:focus {{ border-color: {ink}; }}
            QPushButton:disabled {{ color: {Colors.TEXT_MUTED}; background: {Colors.HOVER_BG}; }}
        """)
        self._last.setStyleSheet(f"""
            QPushButton {{ padding: 5px 9px; border: 1px solid transparent; color: {Colors.TEXT_SECONDARY};
                           border-radius: 15px; font-weight: 500; }}
            QPushButton:hover {{ background: {Colors.HOVER_BG_STRONG}; color: {Colors.TEXT_PRIMARY}; }}
            QPushButton:focus {{ border-color: {Colors.BORDER_ACCENT}; }}
        """)
        self._list.setStyleSheet(
            f"""
            QListView {{ border: 1px solid {Colors.DIVIDER_COLOR}; border-radius: 12px; padding: 2px;
                         background: transparent; outline: none; }}
        """
            + get_unified_scrollbar_style(5)
        )
        self._notice.setStyleSheet(f"{font_size_css(12)} color: {Colors.TEXT_SECONDARY};")
        self._close.setIcon(AppIcon.CLOSE.icon(color=QColor("white")))
        self._copy_btn.setIcon(AppIcon.COPY.icon())
        self._save_btn.setIcon(AppIcon.DOWNLOAD.icon())
        self._upload_btn.setIcon(AppIcon.LINK.icon(color=qcolor_from_token(fg)))
        self.widget.ensurePolished()
        self._list.doItemsLayout()
        self._list.viewport().update()

    def _selection_count(self):
        return sum(r.height() for r in self._list.selectionModel().selection())

    def _selected(self):
        return sorted(i.row() for i in self._list.selectedIndexes())

    def _toggle_all(self):
        if self._selection_count() == len(self._model.turns):
            self._list.clearSelection()
        else:
            self._list.selectAll()

    def _select_last(self):
        index = self._model.index(len(self._model.turns) - 1)
        self._list.selectionModel().setCurrentIndex(index, QItemSelectionModel.ClearAndSelect)
        self._list.scrollToBottom()

    def _selection_changed(self):
        self._revision += 1
        self._update_actions()

    def _update_actions(self):
        total = len(self._model.turns)
        count = self._selection_count()
        compact = self._compact
        preview = self._preview_toggle.isChecked()
        self._all.setTristate(0 < count < total)
        self._all.setCheckState(Qt.Unchecked if not count else Qt.Checked if count == total else Qt.PartiallyChecked)
        self._all.setText(f"{count}/{total} 轮" if compact else f"已选 {count} / {total} 轮")
        self._all.setToolTip("取消全选" if count == total else "全选")
        self._all.setAccessibleName(self._all.toolTip() + "，" + self._all.text())
        self._all.setEnabled(bool(total) and not preview)
        self._last.setText("最后一轮" if compact else "仅最后一轮")
        self._preview_toggle.setText("返回选择" if preview else "预览")
        self._preview_toggle.setIcon((AppIcon.LEFT_ARROW if preview else AppIcon.VIEW).icon(color=self._preview_ink))
        self._last.setVisible(total > 1 and not preview)
        self._preview_toggle.setEnabled(bool(count))
        self._copy_btn.setEnabled(bool(count))
        self._upload_btn.setEnabled(bool(count) and not self._publishing)
        published = self._published
        active = published and published[0] == self._record.get("session_id")
        self._url.setVisible(bool(active))
        self._recopy.setVisible(bool(active))
        url = published[1] if active else ""
        if self._url.text() != url:
            self._url.setText(url)
            self._url.setCursorPosition(0)
        text = "发布链接" if compact else "发布并复制链接"
        notice = "链接通过 EdgeOne 发布，持有链接的人可在 30 分钟内查看。"
        if active:
            notice = f"上次发布了 {published[2]} 轮，链接在 {published[3]:%H:%M} 到期。更改选区后需重新发布。"
            text = "重新发布"
        if self._publishing:
            text = "发布中…"
        if not count:
            notice = "请至少选择一轮对话。" if total else "没有可分享的对话，可在导出菜单中备份完整 JSON。"
        self._upload_btn.setText(text)
        self._notice.setText(notice)
        if count == 1 and total > 1 and self._list.selectionModel().isSelected(self._model.index(total - 1)):
            QTimer.singleShot(0, self._list.scrollToBottom)

    def _release_snapshot(self):
        # 弹窗会复用。关闭后仅保留链接和发布状态，不让长会话随主窗口常驻。
        self._record_provider = None
        self.set_messages({})

    def set_record_provider(self, provider):
        self._record_provider = provider

    def set_messages(self, record, title=""):
        if self._preview_toggle.isChecked():
            self._toggle_preview(False)
        self._details.setChecked(False)
        self._record = record or {}
        messages = self._record.get("messages") or []
        self._title.setText(self._record.get("title") or title or _get_session_title(messages))
        meta = "   ·   ".join(
            filter(None, (self._record.get("project"), str(self._record.get("last_time") or "")[:16]))
        )
        self._meta.setText(meta)
        self._meta.setVisible(bool(meta) and self.height() >= 520)
        self._model.reset_turns(_turns(messages))
        self._list.selectAll()
        self._list.scrollToTop()
        self._selection_changed()

    def _snapshot(self, fmt):
        """刷新流式尾部。轮次变动时先要求重选，避免按旧序号分享另一段对话。"""
        record = self._record
        if self._record_provider:
            try:
                record = self._record_provider()
            except Exception:
                record = None
            if not record or record.get("session_id") != self._record.get("session_id"):
                self._show_info("对话已切换或读取失败，请重新打开分享。", "warning")
                return None
        if fmt == "json":
            return record
        if self._preview_record is not None:
            return self._preview_record
        turns = self._model.turns
        if self._record_provider:
            latest = _turns(record.get("messages") or [])
            if len(latest) != len(turns) or any(
                any(a.messages[0].get(k) != b.messages[0].get(k) for k in ("role", "_turn_id", "content"))
                for a, b in zip(turns, latest)
            ):
                self.set_messages(record)
                self._list.clearSelection()
                self._show_info("对话已变化，请重新选择要分享的轮次。", "warning")
                return None
            turns = self._model.turns = latest
            self._list.viewport().update()
            self._record = record
        selected = self._selected()
        messages = list(_share_messages([turns[i] for i in selected], self._details.isChecked()))
        if not messages:
            self._show_info("所选轮次没有可分享的正文", "warning")
            return None
        title = record.get("title") if len(selected) == len(turns) else None
        return {
            "session_id": record.get("session_id", ""),
            "title": title or _get_session_title(messages),
            "message_count": len(selected),
            "messages": messages,
        }

    def _toggle_preview(self, checked):
        self._preview_record = self._snapshot("markdown") if checked else None
        visible = self._preview_record is not None
        self._preview_toggle.setChecked(visible)

        self._details.setEnabled(not visible)
        self._pages.setCurrentIndex(int(visible))
        self._preview_parts = None
        self._preview_content.clear()
        if visible:
            self._preview_parts = self._preview_chunks(self._preview_record)
            self._more_preview()
        self._update_actions()

    @staticmethod
    def _preview_chunks(record):
        yield record["title"] + "\n", "title"
        for msg in record["messages"]:
            role = msg["role"]
            name = {"user": "你", "assistant": "助手", "tool": f"工具 · {msg['name']}"}[role]
            yield f"\n{name}    {_format_timestamp(msg)}\n", role
            text = _content_to_plain(msg["content"])
            for i in range(0, len(text), 3000):
                yield text[i : i + 3000], ""
            yield "\n", ""

    def _more_preview(self, *_):
        bar = self._preview_content.verticalScrollBar()
        if not self._preview_parts or bar.maximum() - bar.value() > 5:
            return
        cursor = self._preview_content.textCursor()
        cursor.movePosition(QTextCursor.End)
        cursor.beginEditBlock()
        size = 0
        for part, role in self._preview_parts:
            style = QTextCharFormat()
            if role:
                style.setFontWeight(QFont.DemiBold)
                if role != "title":
                    style.setForeground(
                        qcolor_from_token(Colors.TEXT_ACCENT if role == "user" else Colors.TEXT_SECONDARY)
                    )
            cursor.insertText(part, style)
            size += len(part)
            if size > 6000:
                break
        else:
            self._preview_parts = None
        cursor.endEditBlock()

    def _export_menu(self):
        menu = ActionMenu(self)
        for label, fmt, action in (
            ("保存 Markdown 文件", "markdown", self._on_save_file),
            ("保存 HTML 网页", "html", self._on_save_file),
            ("复制 HTML 源码", "html", self._on_copy),
        ):
            item = menu.addAction(label)
            item.setEnabled(bool(self._selection_count()))
            item.triggered.connect(lambda checked, f=fmt, a=action: a(f))
        menu.addSeparator()
        menu.addAction("完整会话 · 含内部上下文").setEnabled(False)
        menu.addAction("保存完整 JSON 备份").triggered.connect(lambda: self._on_save_file("json"))
        menu.addAction("复制完整 JSON").triggered.connect(lambda: self._on_copy("json"))
        menu.exec_once(self._save_btn.mapToGlobal(QPoint(0, -menu.sizeHint().height() - 6)))

    @staticmethod
    def _render(record, fmt):
        if fmt == "json":
            return _export_json(record)
        if fmt == "html":
            return _export_html(record["messages"], record)
        return _export_markdown(record["messages"], record)

    def _on_copy(self, fmt="markdown"):
        if not (record := self._snapshot(fmt)):
            return
        try:
            QApplication.clipboard().setText(self._render(record, fmt))
        except Exception as exc:
            self._show_info(f"复制失败：{exc}", "error")
            return
        # 用户在后台发布期间另行复制了文本，不用稍后返回的链接覆盖它。
        self._revision += 1
        self._show_info(
            {"markdown": "已复制所选对话", "html": "已复制 HTML 源码", "json": "已复制完整 JSON"}[fmt], "success"
        )

    def _on_save_file(self, fmt="markdown"):
        record = self._snapshot(fmt)
        if not record:
            return
        title = record.get("title") or _get_session_title(record["messages"])
        try:
            default = _export_path(title, fmt)
        except OSError as exc:
            self._show_info(f"创建分享目录失败：{exc}", "error")
            return
        filter_str = {"markdown": "Markdown (*.md)", "json": "JSON (*.json)", "html": "HTML (*.html)"}[fmt]
        revision = self._revision
        path, _ = QFileDialog.getSaveFileName(self, "保存文件", str(default), filter_str)
        if not path:
            return
        if not Path(path).suffix:
            path += default.suffix
            if (
                Path(path).exists()
                and QMessageBox.question(
                    self,
                    "替换文件",
                    f"「{Path(path).name}」已存在，确定替换吗？",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                != QMessageBox.Yes
            ):
                return
        if self._revision != revision:
            self._show_info("分享内容已变化，请重新保存。", "warning")
            return
        if self._record_provider and not (record := self._snapshot(fmt)):
            return
        try:
            Path(path).write_text(self._render(record, fmt), encoding="utf-8")
        except Exception as exc:
            self._show_info(f"保存失败：{exc}", "error")
            return
        self._show_info(f"已保存到 {path}", "success")
        _session_export_notice(self._record, len(record["messages"]), title, fmt)(path=path, url="")
        try:
            if os.name == "nt":
                subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            elif sys.platform == "darwin":
                subprocess.Popen(["open", "-R", path])
            else:
                subprocess.Popen(["xdg-open", str(Path(path).parent)])
        except OSError:
            self._show_info("文件已保存，无法打开所在文件夹。", "warning")

    def _on_upload(self):
        if self._publishing or not (record := self._snapshot("html")):
            return
        title = record["title"]
        try:
            path = _export_path(title, "html")
            worker = _EdgeOneDeployThread(record, path)
        except Exception as exc:
            self._show_info(f"准备发布失败：{exc}", "error")
            return
        self._publishing = True
        self._upload_btn.setEnabled(False)
        self._update_actions()
        self._upload_thread = worker
        notify = _session_export_notice(self._record, len(record["messages"]), title, "html")
        finish = partial(
            self._on_upload_finished,
            notify,
            path,
            self._revision,
            self._record.get("session_id"),
            record["message_count"],
        )
        worker.finished_signal.connect(finish)
        worker.finished.connect(worker.deleteLater)
        try:
            worker.start()
        except Exception as exc:
            worker.deleteLater()
            finish(("", str(exc)))

    def _on_upload_finished(self, notify, path, revision, sid, count, result):
        self._publishing = False
        url, error = result
        if path.is_file():
            notify(path=str(path), url=url or "")
        if sip.isdeleted(self):
            return
        if error or not url:
            self._update_actions()
            saved = f"（文件已保存到本地：{path.name}）" if path.is_file() else ""
            self._show_info(f"发布失败：{error or '没有返回链接'}{saved}", "warning")
            return
        from ....dependencies import share_publication

        lifetime = share_publication.link_duration_seconds()
        self._published = (sid, url, count, datetime.now() + timedelta(seconds=lifetime))
        self._expiry.start(lifetime * 1000)
        self._update_actions()
        if self.isVisible() and self._closing_result is None and revision == self._revision:
            self._copy_link()
        else:
            self._show_info("网页已发布，可重新打开原对话的分享窗口复制链接。", "success")

    def _expire_link(self):
        self._published = None
        self._update_actions()

    def _copy_link(self):
        if self._published and self._published[3] > datetime.now() and self._url.text():
            self._revision += 1
            QApplication.clipboard().setText(self._url.text())
            self._show_info(f"已复制链接，有效期至 {self._published[3]:%H:%M}", "success")
        else:
            self._expire_link()
            self._show_info("链接已过期，请重新发布。", "warning")

    def _show_info(self, message: str, level: str = "info"):
        from ...tab_manager_window import TabManagerWindow

        parent = TabManagerWindow.get_instance() or self.window() or self.parent()
        kwargs = {
            "title": "",
            "content": message,
            "duration": 3000,
            "position": InfoBarPosition.TOP_RIGHT,
            "parent": parent,
        }
        if level == "success":
            InfoBar.success(**kwargs)
        elif level == "warning":
            InfoBar.warning(**kwargs)
        elif level == "error":
            InfoBar.error(**kwargs)
        else:
            InfoBar.info(**kwargs)


class _EdgeOneDeployThread(QThread):
    """转换 Markdown、生成本地副本和发布均在后台执行。"""

    finished_signal = pyqtSignal(object)

    def __init__(self, record, path):
        super().__init__()
        self._record = record
        self._path = path

    def run(self):
        try:
            from ....dependencies import share_publication

            text = _export_html(self._record["messages"], self._record)
            self._path.write_text(text, encoding="utf-8")
            result = share_publication.publish_page(text, self._record["title"])
        except Exception as exc:
            result = (None, str(exc))
        self._record = None
        self.finished_signal.emit(result)
