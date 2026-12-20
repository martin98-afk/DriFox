"""卡片 HTML 生成：把 :class:`TranscriptCard` 渲染成单页 DOM 片段。

正文 Markdown → HTML 仍走 ``card_render_core`` 的完整管线（Pygments 高亮、
think/tool 块、mermaid / echarts / KaTeX 容器沿用原产物）；卡片外壳
（气泡 / 操作栏 / 错误条）改为 HTML，不再经过 Qt 部件，布局与配色对齐旧
``MessageCard``（气泡圆角 15px、发送者一侧 5px、身份行默认关闭）。
"""

from __future__ import annotations

import base64
from html import escape
from pathlib import Path
from typing import Any

from app.widgets.transcript.store import TranscriptCard

_ICON_CACHE: dict[tuple, str] = {}
_FILE_ICON_CACHE: dict[tuple, str] = {}


def _is_light_theme() -> bool:
    try:
        from app.utils.theme_manager import theme_manager

        return bool(theme_manager.is_light_theme())
    except Exception:
        return False


def _icon_data_uri(name: str, size: int = 12) -> str:
    """主题感知图标 → PNG data URI（无 QApplication 的纯单测环境返回空串）。"""
    if not name:
        return ""
    try:
        from PyQt5.QtWidgets import QApplication

        if QApplication.instance() is None:
            return ""
        key = (name, int(size), _is_light_theme())
        cached = _ICON_CACHE.get(key)
        if cached is not None:
            return cached
        from PyQt5.QtCore import QBuffer, QByteArray, QIODevice

        from app.utils.utils import get_icon

        icon = get_icon(name)
        if icon.isNull():
            _ICON_CACHE[key] = ""
            return ""
        pixmap = icon.pixmap(int(size), int(size))
        if pixmap.isNull():
            _ICON_CACHE[key] = ""
            return ""
        data = QByteArray()
        buf = QBuffer(data)
        buf.open(QIODevice.WriteOnly)
        pixmap.save(buf, "PNG")
        buf.close()
        uri = "data:image/png;base64," + base64.b64encode(bytes(data)).decode("ascii")
        _ICON_CACHE[key] = uri
        return uri
    except Exception:
        return ""


def _file_icon_data_uri(path: str) -> str:
    """插件图标文件 → data URI（按路径 + mtime 缓存）。"""
    raw = str(path or "").strip()
    if not raw:
        return ""
    try:
        p = Path(raw)
        if not p.is_file():
            return ""
        stat = p.stat()
        key = (str(p), int(stat.st_mtime_ns), int(stat.st_size))
        cached = _FILE_ICON_CACHE.get(key)
        if cached is not None:
            return cached
        suffix = p.suffix.lower()
        if suffix == ".svg":
            mime = "image/svg+xml"
        elif suffix in (".jpg", ".jpeg"):
            mime = "image/jpeg"
        elif suffix == ".webp":
            mime = "image/webp"
        else:
            mime = "image/png"
        uri = f"data:{mime};base64," + base64.b64encode(p.read_bytes()).decode("ascii")
        _FILE_ICON_CACHE[key] = uri
        return uri
    except Exception:
        return ""


def _plugin_footer_actions(role: str) -> list[dict]:
    """读取插件注册的页脚按钮（按 role 过滤，保持注册表 priority 顺序）。"""
    try:
        from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

        actions = UIPluginRegistry.get_instance().get_footer_actions()
    except Exception:
        return []
    light = _is_light_theme()
    out: list[dict] = []
    for info in actions:
        info_role = str(getattr(info, "role", "assistant") or "assistant")
        if info_role not in (role, "both"):
            continue
        path = ""
        if light:
            path = str(getattr(info, "icon_light_path", "") or "")
        if not path:
            path = str(getattr(info, "icon_path", "") or "")
        out.append(
            {
                "action_id": str(getattr(info, "action_id", "") or ""),
                "tooltip": str(getattr(info, "tooltip", "") or ""),
                "icon": _file_icon_data_uri(path),
            }
        )
    return out


def _plugin_action_button(info: dict) -> str:
    aid = info.get("action_id") or ""
    tip = info.get("tooltip") or aid
    icon = info.get("icon") or ""
    inner = f'<img src="{_e(icon)}" alt="">' if icon else _e(tip[:2] or "插")
    return (
        f'<button type="button" class="tcard__iconbtn" data-action="plugin_footer" '
        f'data-action-id="{_e(aid)}" title="{_e(tip)}">{inner}</button>'
    )


def _e(value: Any) -> str:
    return escape(str(value if value is not None else ""), quote=True)


def render_markdown_body(markdown_text: str, *, streaming: bool = False) -> str:
    """Markdown → 正文 HTML。复用 ``card_render_core`` 的渲染管线。"""
    text = markdown_text or ""
    if not text.strip():
        return ""
    try:
        from app.widgets.card_render_core import (
            _protect_inline_svg_blocks,
            _render_markdown_to_html_cached,
            _resolve_image_src,
            _sanitize_incomplete_markdown,
        )

        if streaming:
            safe = _protect_inline_svg_blocks(_sanitize_incomplete_markdown(text))
            html = _render_markdown_to_html_cached(safe)
        else:
            html = _render_markdown_to_html_cached(text)
        return _resolve_image_src(html)
    except Exception:
        return f"<pre>{escape(text)}</pre>"


def _body_html(card: TranscriptCard) -> str:
    """正文 HTML：缓存 html → markdown → 标准内容块兜底。"""
    if card.html:
        return card.html
    body = card.body_html()
    if body:
        return body
    content = card.content
    if isinstance(content, str) and content.strip():
        return render_markdown_body(content, streaming=card.streaming)
    if isinstance(content, list) and content:
        try:
            from app.core.conversation.message_content import content_to_markdown

            return render_markdown_body(content_to_markdown(content), streaming=card.streaming)
        except Exception:
            return ""
    return ""


def _group_button_html(start: int, opened: bool, label: str, suffix: str, item_htmls: list, streaming: bool) -> str:
    import re

    group_html = "".join(item_htmls)
    icon_src = ""
    m = re.search(r'<img[^>]+src="([^"]+)"', group_html)
    if m:
        icon_src = m.group(1)
    mono = "dfx-ti-mono" in group_html
    failed = suffix or ""
    if failed and failed[0] in "，,、· ":
        label = label + failed[0]
        failed = failed[1:]
    attrs = [
        'class="dfx-group-button"',
        'type="button"',
        f'data-group-start="{start}"',
        f'aria-expanded="{"true" if opened else "false"}"',
    ]
    if not opened:
        attrs.append("data-group-complete")
    if mono:
        attrs.append("data-group-icon-mono")
    style = f" style=\"--dfx-group-icon:url('{_e(icon_src)}')\"" if icon_src else ""
    label_html = f'<span class="dfx-group-label">{_e(label)}</span>'
    fail_html = f'<span class="dfx-group-fail">{_e(failed)}</span>' if failed else ""
    button = f"<button {' '.join(attrs)}{style}>{label_html}{fail_html}</button>"
    live_attr = ' data-live="true"' if streaming else ""
    hidden_attr = "" if opened else " data-group-hidden"
    panel = f'<div class="dfx-group-body"{live_attr}{hidden_attr}><div class="dfx-group-items">{group_html}</div></div>'
    return button + panel


def _render_blocks(card: TranscriptCard):
    """用块级渲染管线生成 (正文 HTML, 工具/思考区 HTML)；无块源返回 None。"""
    blocks = card.content
    if not isinstance(blocks, list) or not blocks or not all(isinstance(b, dict) for b in blocks):
        return None
    try:
        from app.plugins.contracts.message_layout import (
            ORIGINAL,
            describe_group,
            layout_items,
            selected_mode,
        )
        from app.widgets.render import RenderCtx, active_block_index, render_message

        mode = card.meta.get("output_mode") if card.role == "assistant" else ORIGINAL
        if mode is None and card.role == "assistant":
            mode = selected_mode()
        streaming = bool(card.streaming)
        layout_mode = mode.layout_for(streaming)
        compact = bool(layout_mode.grouped)
        try:
            from app.utils.theme_manager import theme_manager

            style = "friendly" if theme_manager.is_light_theme() else "dracula"
        except Exception:
            style = "dracula"
        try:
            from app.utils.diff_highlight import set_diff_highlight_style
            from app.widgets.card_render_core import (
                _HISTORY_TOOL_CAPS,
                _code_font_size,
                _update_icon_prefix,
                current_icon_prefix,
                set_pygments_style,
            )

            set_pygments_style(style)
            set_diff_highlight_style(style)
            _update_icon_prefix()
            icon_prefix = current_icon_prefix()
            code_font_size = _code_font_size()
        except Exception:
            _HISTORY_TOOL_CAPS = None
            icon_prefix = ""
            code_font_size = 13
        is_history = bool(card.meta.get("is_history"))
        ctx = RenderCtx(
            streaming=streaming,
            compact=compact,
            inline_groups=compact,
            lazy_body=False,
            heavy_caps=_HISTORY_TOOL_CAPS if is_history else None,
            tool_fingerprints=frozenset(card.meta.get("finished_tool_fingerprints") or ()),
            pygments_style=style,
            icon_prefix=icon_prefix,
            code_font_size=code_font_size,
        )
        active = active_block_index(blocks, streaming)
        live_index = None
        live_html = ""
        if active is not None:
            from app.widgets.card_viewers import CodeWebViewer

            block = blocks[active]
            reasoning = block.get("type") == "reasoning"
            text = str(block.get("content" if reasoning else "text") or "")
            if active < len(blocks) - 1:
                active = -1
            elif text and (reasoning or not CodeWebViewer._has_prose_markup(text)):
                live_index = active
                live_html = CodeWebViewer._v2_live_html(text, reasoning)

        signature = (compact, ctx.heavy_caps, style, icon_prefix, code_font_size)
        previous = card.meta.get("_rendered") if card.meta.get("_render_signature") == signature else None
        mr = render_message(
            blocks,
            ctx,
            active_index=active,
            live_index=live_index,
            live_html=live_html,
            previous=previous,
            char_count=(streaming and not compact),
        )
        if streaming:
            card.meta["_rendered"] = mr
            card.meta["_render_signature"] = signature
        else:
            card.meta.pop("_rendered", None)
            card.meta.pop("_render_signature", None)

        def wrap(block):
            return f'<div data-block-wrapper="1" data-render-key="{_e(block.key)}">{block.html}</div>'

        if compact:
            block_htmls = [wrap(b) for b in mr.content]
            kinds = []
            for i, r in enumerate(mr.content):
                blk = blocks[i] if i < len(blocks) else {}
                if getattr(r, "home", "") == "tool":
                    kinds.append(r.kind)
                elif r.kind == "text" and not str(blk.get("text") or "").strip():
                    kinds.append("blank")
                else:
                    kinds.append("body")
            items = layout_items(tuple(kinds), blocks) if layout_mode.plan is not None else None
            layout_kinds = tuple(item.kind for item in items) if items is not None else tuple(kinds)
            try:
                groups = list(layout_mode.layout(layout_kinds, streaming=streaming, items=items))
            except Exception:
                groups = []
            group_map = {}
            for start, stop, opened in groups:
                if not (0 <= start < stop <= len(block_htmls)):
                    continue
                try:
                    label, suffix = describe_group(layout_mode, layout_kinds[start:stop], blocks[start:stop])
                except Exception:
                    label, suffix = "消息详情", ""
                group_map[start] = (stop, bool(opened), label, suffix)
            parts = []
            i = 0
            while i < len(block_htmls):
                if i in group_map:
                    stop, opened, label, suffix = group_map[i]
                    parts.append(_group_button_html(i, opened, label, suffix, block_htmls[i:stop], streaming))
                    i = stop
                else:
                    parts.append(block_htmls[i])
                    i += 1
            return "".join(parts), ""
        content_html = "".join(wrap(b) for b in mr.content if b.html)
        tool_html = "".join(wrap(b) for b in mr.tool if b.html)
        return content_html, tool_html
    except Exception:
        return None


def _tool_section_html(tool_html: str, card: TranscriptCard) -> str:
    if not tool_html:
        return ""
    import re

    think_n = len(re.findall(r'class="[^"]*\bthink-(?:block|streaming|compact)\b', tool_html))
    tool_n = len(re.findall(r'class="[^"]*\btool-block\b', tool_html))
    fail_n = tool_html.count('data-tool-success="false"')
    parts = []
    if think_n:
        parts.append(f"{think_n} 次思考")
    if tool_n:
        parts.append(f"{tool_n} 次操作")
    if fail_n:
        parts.append(f"{fail_n} 次失败操作")
    count_text = " · ".join(parts)
    collapsed = "false" if card.streaming else "true"
    expanded = "true" if collapsed == "false" else "false"
    count_style = "" if count_text else ' style="display:none"'
    return (
        f'<div class="tcard__tool-section" data-collapsed="{collapsed}">'
        f'<div class="tcard__tool-separator" role="button" tabindex="0" aria-expanded="{expanded}">'
        '<span class="chevron">▾</span>'
        '<span class="ts-label">工具与思考</span>'
        f'<span class="ts-count"{count_style}>{_e(count_text)}</span>'
        '<span class="tool-separator-tooltip">点击折叠/展开工具与思考区</span>'
        "</div>"
        f'<div class="tcard__tools">{tool_html}</div>'
        "</div>"
    )


def _identity_enabled() -> bool:
    """旧卡片的身份行开关（设置项，默认关）。"""
    try:
        from app.utils.config import Settings

        return bool(Settings.get_instance().ui_message_identity.value)
    except Exception:
        return False


def _identity_html(card: TranscriptCard, role: str) -> str:
    if not _identity_enabled():
        return ""
    ident = card.identity or {}
    if not isinstance(ident, dict):
        ident = ident.to_dict() if hasattr(ident, "to_dict") else {}
    if role == "user":
        name = ident.get("name") or ident.get("display_name") or "User"
        avatar = ident.get("avatar") or "U"
        cls = "tcard__identity tcard__identity--right"
    else:
        name = ident.get("name") or "Drifox"
        avatar = ident.get("avatar") or "AI"
        cls = "tcard__identity"
    ts = f'<span class="tcard__time">{_e(card.timestamp)}</span>' if card.timestamp else ""
    return (
        f'<div class="{cls}">'
        f'<span class="tcard__avatar">{_e(avatar)}</span>'
        f'<span class="tcard__name">{_e(name)}</span>{ts}'
        "</div>"
    )


def _attachments_html(card: TranscriptCard) -> str:
    parts: list[str] = []
    for item in card.attachments or []:
        if not isinstance(item, dict):
            continue
        src = item.get("src") or item.get("data_uri") or ""
        path = item.get("path") or ""
        if not src and path:
            try:
                src = Path(str(path)).as_uri()
            except ValueError:
                continue
        if src:
            parts.append(f'<img class="tcard__attachment" src="{_e(src)}" alt="" loading="lazy" draggable="false">')
    if not parts:
        return ""
    return '<div class="tcard__attachments">' + "".join(parts) + "</div>"


def _button(action: str, label: str, *, title: str = "", extra: str = "") -> str:
    return (
        f'<button type="button" class="tcard__btn" data-action="{_e(action)}" '
        f'title="{_e(title or label)}"{extra}>{_e(label)}</button>'
    )


def _icon_button(action: str, icon_name: str, label: str, *, extra: str = "", size: int = 12) -> str:
    icon = _icon_data_uri(icon_name, size)
    inner = f'<img src="{_e(icon)}" alt="">' if icon else _e(label)
    return (
        f'<button type="button" class="tcard__iconbtn" data-action="{_e(action)}" '
        f'title="{_e(label)}"{extra}>{inner}</button>'
    )


def _footer_stats_html(card: TranscriptCard) -> str:
    stats = card.meta.get("footer_stats")
    if not isinstance(stats, list):
        return ""
    parts: list[str] = []
    for item in stats:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "")
        if not text:
            continue
        color = str(item.get("color") or "")
        tip = str(item.get("tooltip") or "")
        style = f' style="color:{_e(color)}"' if color else ""
        title = f' title="{_e(tip)}"' if tip else ""
        parts.append(f'<span class="tcard__stat"{style}{title}>{_e(text)}</span>')
    return "".join(parts)


def _fmt_stats(meta: dict) -> str:
    elapsed = meta.get("elapsed")
    if isinstance(elapsed, (int, float)) and elapsed > 0:
        return f"{elapsed:.1f}s"
    return ""


def _options_html(card: TranscriptCard) -> str:
    options = card.meta.get("interactive_options")
    if not isinstance(options, list) or not options:
        return ""
    parts = []
    for idx, option in enumerate(options):
        if not isinstance(option, dict):
            continue
        label = option.get("label") or option.get("text") or str(option)
        parts.append(
            f'<button type="button" class="tcard__btn tcard__option" '
            f'data-action="option_pick" data-index="{idx}">{_e(label)}</button>'
        )
    if not parts:
        return ""
    return '<div class="tcard__options">' + "".join(parts) + "</div>"


def render_card_html(card: TranscriptCard, *, native: bool = False) -> str:
    """生成整张卡片的 HTML 片段（单页里 ``article.tcard`` 一颗）。"""
    role = (card.role or "assistant").lower()
    classes = ["tcard", f"tcard--{role}"]
    if role == "assistant":
        try:
            from app.plugins.contracts.message_layout import selected_mode

            mode = card.meta.get("output_mode") or selected_mode()
            if mode.layout_for(bool(card.streaming)).grouped:
                classes.append("tcard--compact")
        except Exception:
            pass
    if card.streaming:
        classes.append("is-streaming")
    if card.error:
        classes.append("is-error")
    cid = _e(card.card_id)
    if native and role == "user":
        return f'<article class="tcard tcard--user tcard--native" data-card-id="{cid}"></article>'
    body_html = "" if native else _body_html(card)
    identity = "" if native else _identity_html(card, role)
    attachments = _attachments_html(card)

    if role == "welcome":
        return (
            f'<article class="{" ".join(classes)}" data-card-id="{cid}" data-role="welcome">'
            '<div class="welcome-page">'
            f'<div class="tcard__body">{body_html}</div>'
            "</div>"
            "</article>"
        )

    if role == "user":
        action_parts = [_plugin_action_button(info) for info in _plugin_footer_actions("user")]
        action_parts.append(_icon_button("copy_card", "复制", "复制", size=16))
        action_parts.append(_icon_button("undo_card", "撤销", "撤销到这里", size=16))
        action_parts.append(_icon_button("delete_card", "删除", "删除", size=16))
        actions = '<div class="tcard__actions">' + "".join(action_parts) + "</div>"
        return (
            f'<article class="{" ".join(classes)}" data-card-id="{cid}" data-role="{_e(role)}">'
            f"{identity}"
            f'<div class="tcard__bubble"><div class="tcard__body">{body_html}</div>{attachments}</div>'
            f"{actions}"
            "</article>"
        )

    rendered = _render_blocks(card)
    if native and rendered is None:
        body_html = _body_html(card)
    if rendered is not None:
        content_html, tool_html = rendered
        body_html = content_html
        tool_section = _tool_section_html(tool_html, card)
        if tool_section:
            body_html = (body_html + tool_section) if card.streaming else (tool_section + body_html)

    error_html = (
        f'<div class="tcard__error">{_e(card.error_message)}</div>' if card.error and card.error_message else ""
    )
    options = _options_html(card)
    if native:
        classes.append("tcard--native")
        return (
            f'<article class="{" ".join(classes)}" data-card-id="{cid}" data-role="{_e(role)}">'
            f'<div class="tcard__body">{body_html}{attachments}{error_html}{options}</div></article>'
        )
    footer_parts: list[str] = []
    if card.model_name:
        footer_parts.append(
            '<button type="button" class="tcard__model" data-action="model_click" '
            f'data-model="{_e(card.model_name)}" data-config="{_e(card.config_id)}" '
            f'data-provider="{_e(card.provider_name)}">{_e(card.model_name)}</button>'
        )
    stats = _fmt_stats(card.meta)
    if stats:
        footer_parts.append(f'<span class="tcard__stats">{_e(stats)}</span>')
    footer_parts.append(_footer_stats_html(card))
    footer_parts.append('<span class="tcard__spacer"></span>')
    footer_parts.append(_icon_button("branch_card", "分支", "从此条分支新对话", size=12))
    footer_parts.append(_icon_button("copy_card", "复制", "复制", size=12))
    for info in _plugin_footer_actions("assistant"):
        footer_parts.append(_plugin_action_button(info))
    footer = '<footer class="tcard__footer">' + "".join(footer_parts) + "</footer>"
    return (
        f'<article class="{" ".join(classes)}" data-card-id="{cid}" data-role="{_e(role)}">'
        f"{identity}"
        f'<div class="tcard__bubble"><div class="tcard__body">{body_html}</div>'
        f"{attachments}{error_html}{options}</div>"
        f"{footer}"
        "</article>"
    )
