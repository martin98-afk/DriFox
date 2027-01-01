"""把子代理和团队来信追加到桌面消息卡，保留流式块和工具锚点。"""

from __future__ import annotations

from typing import Any, Dict


def _mail_block(card: Any, delivery_id: str, kind: str = "subagent_mail") -> dict | None:
    blocks = getattr(card, "_content_data", None) or getattr(card, "_pending_content", None)
    if not isinstance(blocks, list) or not delivery_id:
        return None
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") != "custom":
            continue
        data = block.get("data")
        if block.get("custom_type") == kind and isinstance(data, dict):
            if str(block.get("_delivery_id") or data.get("event_id") or "") == delivery_id:
                return block
    return None


def update_mail_custom_block(card: Any, delivery_id: str, meta: dict) -> bool:
    block = _mail_block(card, delivery_id)
    if block is None:
        return False
    if block["data"] != meta:
        block["data"] = dict(meta)
        # 同一轮可能连续答复多封提问。立即更新引用数据，按现有流式节拍合并重绘。
        _refresh_mail(card, getattr(card, "_content_data", None) or card._pending_content, False)
    return True


def append_batch_tail_mail(cards, batch):
    """按正式批次补齐插话之前的连续引用，不能跨工具或跨回复移动它们。"""
    from ..utils.memory_governor import _is_sip_deleted

    for card in reversed(cards or ()):
        if _is_sip_deleted(card) or card.role != "assistant":
            continue
        start = len(batch)
        while start and batch[start - 1].get("_quote_meta"):
            start -= 1
        for message in batch[start:]:
            meta = message.get("_quote_meta")
            if meta and not meta.get("starts_reply"):
                event = message.get("_quote_delivery_id", "")
                if message.get("_team_quote"):
                    append_mail_custom_block(card, meta, event, kind="team_mail")
                else:
                    card.append_subagent_mail(meta, event)
        return


def append_mail_custom_block(
    card: Any, meta: Dict[str, Any], delivery_id: str = "", *, immediate_end: bool = True, kind: str = "subagent_mail"
) -> bool:
    """把「内联引用段 custom 块」原地追加到卡片 _content_data 末尾（引用稳定）。

    与 MessageCard.append_text 原地追加块同理：不调用 set_content / ensure_content_blocks
    重建字典列表，保住流式期间 ``_tool_anchor_refs`` 对既有块对象的引用身份。
    """
    return _append_mail_blocks(card, [(meta, delivery_id)], kind, immediate_end)


def append_reply_quotes(card, quotes):
    """连续引用属于同一个新回复，完成去重和追加后只通知一次布局。"""
    # 密集来信先完成数据提交，渲染交给现有流式定时器，与紧随的正文合并。
    return _append_mail_blocks(card, quotes, "subagent_mail", len(quotes) == 1)


def _append_mail_blocks(card, quotes, kind, immediate_end):
    changed = False
    for meta, delivery_id in quotes:
        if not isinstance(meta, dict) or not meta.get("body"):
            continue
        delivery_id = str(delivery_id or meta.get("event_id") or "")
        if delivery_id and _mail_block(card, delivery_id, kind) is not None:
            continue
        if not changed and hasattr(card, "_solidify_text_blocks"):
            card._solidify_text_blocks()
        _append_block(card, meta, delivery_id, kind)
        changed = True
    if changed:
        if hasattr(card, "_dismiss_waiting_indicator"):
            card._dismiss_waiting_indicator()
        _refresh_mail(card, card._content_data, immediate_end)
    return changed


def _append_block(card, meta, delivery_id, kind):
    cd = getattr(card, "_content_data", None)
    block: Dict[str, Any] = {
        "type": "custom",
        "custom_type": kind,
        "data": dict(meta),
        "_delivery_id": delivery_id,
    }
    if not isinstance(cd, list):
        cd = []
        card._content_data = cd
    elif not cd:
        # 若卡片还没渲染、缓冲在 _pending_content，把缓冲内容迁移到 _content_data 保持一致
        pc = getattr(card, "_pending_content", None)
        if isinstance(pc, list) and pc:
            cd.extend(dict(x) if isinstance(x, dict) else x for x in pc)
            card._pending_content = pc
    cd.append(block)


def _refresh_mail(card, cd, immediate_end):
    viewer = getattr(card, "viewer", None)
    lazy_rendered = getattr(card, "_lazy_rendered", False)
    if lazy_rendered and viewer is not None:
        # 非 v2 纯 markdown 增量模式：更新 markdown 缓存来保证 book keeping 正确
        if (
            hasattr(viewer, "_markdown_text")
            and hasattr(viewer, "set_text")
            and not getattr(viewer, "_render_v2", True)
        ):
            from ..dependencies import engine_messages

            rendered = engine_messages.content_to_markdown(cd)
            viewer._markdown_text = rendered
            viewer.set_text(rendered)
        elif hasattr(card, "_render_tool_progress"):
            card.viewer._lazy_markdown_cb = card._build_incremental_md
            card._render_tool_progress(immediate=immediate_end)
    else:
        card._pending_content = cd
    if hasattr(card, "_height_cache") and isinstance(card._height_cache, dict):
        card._height_cache.clear()
    card._content_just_loaded = True
