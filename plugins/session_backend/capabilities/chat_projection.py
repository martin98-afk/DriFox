"""Read-only compact conversation pages. No UI or runtime/tool payloads."""
import re
from typing import Any
from uuid import uuid4

_HOOK_BLOCK = re.compile(r"<system-reminder>\s*<([a-z0-9-]+-hook)>.*?</\1>\s*</system-reminder>", re.DOTALL)


def _visible_message(message: Any) -> bool:
    """与桌面一致，独立用户轮次和普通任务邮件保留，内部 hook 通知隐藏。"""
    if not isinstance(message, dict):
        return True
    if message.get("role") == "user" and isinstance(message.get("_turn_id"), str) and message["_turn_id"]:
        return True
    event = message.get("_hook_event")
    if event == "MobileSteer" and message.get("role") == "user":
        return True
    if event and event != "TeamMail":
        return False
    content = message.get("content")
    if isinstance(content, list):
        texts = (b.get("text") for b in content if isinstance(b, dict) and b.get("type") == "text")
    else:
        texts = (content,)
    for text in texts:
        if isinstance(text, str) and "<" in text:
            if "<team-mail-hook>" in text.lower() or (not event and _HOOK_BLOCK.search(text)):
                return False
    return True


def _chat_text(content):
    """混合内容中只读正文块，跳过推理、工具结果及内嵌媒体。"""
    if isinstance(content, str):
        return content
    blocks = content if isinstance(content, list) else [content]
    parts = []
    for block in blocks:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") in (None, "text", "input_text", "output_text"):
            value = block.get("text") or block.get("content")
            if isinstance(value, str):
                parts.append(value)
    return "\n".join(parts)


def _chat_message(message, index):
    text = _chat_text(message.get("content"))
    if message["role"] == "user":
        paths = message.get("_input_attachments") or message.get("_image_attachments") or []
        if paths:
            names = [str(path).replace("\\", "/").rsplit("/", 1)[-1] for path in paths]
            text = str(message.get("_raw_input_text", text) or "")
            text = "\n".join(filter(None, [text, "附件 · " + "、".join(names)]))
        if not text.strip():
            text = "附件消息"
    return {"role": message["role"], "content": text, "index": index}



def message_version(session):
    version = getattr(session, "_messages_version", None)
    if not isinstance(version, int):
        return ""
    epoch = getattr(session, "_message_version_epoch", None)
    if epoch is None:
        epoch = session._message_version_epoch = uuid4().hex
    return f"{epoch}:{version}"


def visible_chat_rows(messages):
    """原始索引与可见消息的一一映射，分页和消息操作使用同一口径。"""
    return [
        (i, m) for i, m in enumerate(messages)
        if isinstance(m, dict) and m.get("role") in ("user", "assistant")
        and _visible_message(m)
        and (m["role"] == "user" or _chat_text(m.get("content")).strip())
    ]


def chat_page(session, tail, before=None, known_version=""):
    """Project only chat-visible rows inside the owning backend process."""
    if type(tail) is not int or not 1 <= tail <= 120:
        return {}
    if before is not None and (type(before) is not int or not 0 <= before <= 999_999_999):
        return {}
    version = message_version(session)
    result = {
        "chat_page": True,
        "session_id": session.session_id,
        "name": str(getattr(session, "name", "") or ""),
        "message_version": version,
    }
    if before is None and version and known_version == version:
        return {**result, "messages_unchanged": True}
    # Skip tool rows before inspecting content; retain only chat-visible rows.
    raw = [m for _, m in visible_chat_rows(getattr(session, "messages", None) or [])]
    total = len(raw)
    end = total if before is None else min(total, before)
    offset = max(0, end - tail)
    return {
        **result, "total": total, "offset": offset,
        "messages": [_chat_message(m, offset + i) for i, m in enumerate(raw[offset:end])],
    }
