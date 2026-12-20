"""卡片 HTML 生成：把 :class:`TranscriptCard` 渲染成单页 DOM 片段。

正文 Markdown → HTML 仍走 ``card_render_core`` 的完整管线（Pygments 高亮、
think/tool 块、mermaid / echarts / KaTeX 容器沿用原产物）；卡片外壳
（头像行 / 气泡 / 操作栏 / 错误条）改为 HTML，不再经过 Qt 部件。
"""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Any

from app.widgets.transcript.store import TranscriptCard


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
            parts.append(
                f'<img class="tcard__attachment" src="{_e(src)}" alt="" '
                'loading="lazy" draggable="false">'
            )
    if not parts:
        return ""
    return '<div class="tcard__attachments">' + "".join(parts) + "</div>"


def _button(action: str, label: str, *, title: str = "", extra: str = "") -> str:
    return (
        f'<button type="button" class="tcard__btn" data-action="{_e(action)}" '
        f'title="{_e(title or label)}"{extra}>{_e(label)}</button>'
    )


def _fmt_stats(meta: dict) -> str:
    parts: list[str] = []
    elapsed = meta.get("elapsed")
    if isinstance(elapsed, (int, float)) and elapsed > 0:
        parts.append(f"{elapsed:.1f}s")
    usage = meta.get("token_usage")
    if isinstance(usage, dict):
        total = usage.get("total_tokens") or usage.get("total")
        if isinstance(total, (int, float)) and total > 0:
            parts.append(f"{int(total):,} tokens")
    return " · ".join(parts)


def render_card_html(card: TranscriptCard) -> str:
    """生成整张卡片的 HTML 片段（单页里 ``article.tcard`` 一颗）。"""
    role = (card.role or "assistant").lower()
    classes = ["tcard", f"tcard--{role}"]
    if card.streaming:
        classes.append("is-streaming")
    if card.error:
        classes.append("is-error")
    cid = _e(card.card_id)
    ts = f'<span class="tcard__time">{_e(card.timestamp)}</span>' if card.timestamp else ""
    body = f'<div class="tcard__body">{card.body_html()}</div>'
    attachments = _attachments_html(card)

    if role == "user":
        ident = card.identity or {}
        name = ident.get("name") or ident.get("display_name") or "你"
        head = f'<div class="tcard__meta"><span class="tcard__name">{_e(name)}</span>{ts}</div>'
        actions = (
            '<div class="tcard__actions">'
            + _button("copy_card", "复制")
            + _button("edit_card", "编辑")
            + _button("delete_card", "删除")
            + "</div>"
        )
        return (
            f'<article class="{" ".join(classes)}" data-card-id="{cid}" data-role="{_e(role)}">'
            f"{head}"
            f'<div class="tcard__bubble">{body}{attachments}</div>'
            f"{actions}"
            "</article>"
        )

    ident = card.identity or {}
    name = ident.get("name") or "DriFox"
    avatar = ident.get("avatar") or "AI"
    header = (
        '<header class="tcard__header">'
        f'<span class="tcard__avatar">{_e(avatar)}</span>'
        f'<span class="tcard__name">{_e(name)}</span>{ts}'
        "</header>"
    )
    error_html = f'<div class="tcard__error">{_e(card.error_message)}</div>' if card.error and card.error_message else ""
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
    footer_parts.append('<span class="tcard__spacer"></span>')
    footer_parts.append(_button("copy_card", "复制"))
    footer_parts.append(_button("retry_card", "重试"))
    footer_parts.append(_button("branch_card", "分支"))
    footer = '<footer class="tcard__footer">' + "".join(footer_parts) + "</footer>"
    return (
        f'<article class="{" ".join(classes)}" data-card-id="{cid}" data-role="{_e(role)}">'
        f"{header}"
        f'<div class="tcard__bubble">{body}{error_html}{footer}</div>'
        "</article>"
    )
