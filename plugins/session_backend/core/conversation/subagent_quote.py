# -*- coding: utf-8 -*-
"""子代理 → 主智能体 mailbox 消息的「内联引用段」投影与展示纯函数。

核心约束：
- 持久层消息始终是 ``role="user"``、``_hook_injected=True``，附带 ``_subagent_mail`` 信封；
  模型与界面只接收回复正文，子代理思考留在它自己的检查点和日志中。
- 展示层只把 ``group_messages_for_display`` 批次里的条目投影成 ``_subagent_quote=True``
  占位，由 UI 层转成 ``custom_type="subagent_mail"`` 的 custom 块渲染。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

QUOTE_HOOK_EVENTS = frozenset({"SubAgentFinished", "SubAgentMessage"})

_LEGACY_TITLE = re.compile(
    r"^(子代理任务完成|子代理进展|子代理提问)\s*[:：]?\s*(?:✅|❌)?\s*(?:\[([^\]]+)\])?\s*(.*)$",
    re.DOTALL,
)
_LEGACY_THREAD = re.compile(r"\(thread_id=([^,)\s]+),\s*turn_id=([^)\s]+)\)")
_LEGACY_TASK_ID = re.compile(r"\(id:\s*([^)]*)\)")


# 有些供应商把推理放在 content 内。只在拼齐流之后处理，代码中的标签仍是正文。
_REPLY_MARKER = re.compile(r"(`+|~{3,})|<(/?)think\s*>", re.IGNORECASE)


def visible_reply(text: str) -> str:
    """去掉子代理结果中的思考块。截断的思考不能成为主会话的回信。"""
    # 只有开标签能触发删除。大量含比较运算符的代码无需逐字符匹配 Markdown。
    if not text or ("<t" not in text and "<T" not in text):
        return text
    parts = []
    code = ""
    depth = start = 0
    for marker in _REPLY_MARKER.finditer(text):
        if delimiter := marker[1]:
            if depth:
                continue  # 思考里未配对的 Markdown 标记不能吞掉后续公开答复
            if not code:
                code = delimiter
            elif delimiter == code:
                code = ""
        elif code:
            continue
        elif marker[2]:
            if depth:
                depth -= 1
                if not depth:
                    start = marker.end()
        else:
            if not depth:
                parts.append(text[start : marker.start()])
            depth += 1
    if not parts:
        return text
    if not depth:
        parts.append(text[start:])
    return "".join(parts).strip()


def public_mail_content(text: str, mail: dict | None) -> tuple[str, dict | None]:
    """兼容旧收件箱和存档。同步替换模型正文与展示信封，保留投递号和任务指令。"""
    raw = mail.get("body") if isinstance(mail, dict) else None
    if isinstance(raw, str) and raw:
        reply = visible_reply(raw) or "无执行结果"
        if reply != raw:
            mail = {**mail, "body": reply}
            if text.endswith(raw):
                return text[: -len(raw)] + reply, mail
    return visible_reply(text) or "无执行结果", mail


def is_pending_mail(message: dict) -> bool:
    mail = message.get("_subagent_mail")
    return isinstance(mail, dict) and mail.get("pending") is True


def clean_quote_envelope(raw: Any) -> Optional[Dict[str, Any]]:
    """清洗投递信封；缺干净正文时返回 None（由调用方回落到文本解析）。"""
    if not isinstance(raw, dict):
        return None
    body = str(raw.get("body") or "").strip()
    if body:
        body = visible_reply(body) or "无执行结果"
    if body and body.startswith("<") and "-hook>" in body:
        # 兼容部分路径把 _format_hook_output 包裹后的文本塞入 body 的情况
        body = re.sub(r"<[^>]*-hook>.*", "", body, flags=re.DOTALL).strip()
    if not body:
        return None
    kind = str(raw.get("kind") or "report").strip().lower()
    if kind not in ("report", "question", "final"):
        kind = "report"
    label = str(raw.get("label") or raw.get("agent") or "子代理").strip() or "子代理"
    return {
        "kind": kind,
        "label": label,
        "body": body,
        "prompt": str(raw.get("prompt") or "").strip(),
        "thread_id": str(raw.get("thread_id") or "").strip(),
        "turn_id": str(raw.get("turn_id") or "").strip(),
        "agent": str(raw.get("agent") or "").strip(),
        "event_id": str(raw.get("event_id") or "").strip(),
        "terminal": str(raw.get("terminal") or "").strip(),
        **({"starts_reply": True} if raw.get("starts_reply") is True else {}),
        **({"reply_group": str(raw["reply_group"])} if raw.get("reply_group") else {}),
        **({"answered": True} if kind == "question" and raw.get("answered") is True else {}),
        **({"ts_ms": int(raw["ts_ms"])} if isinstance(raw.get("ts_ms"), (int, float)) else {}),
    }


def extract_quote_meta(msg: Any) -> Optional[Dict[str, Any]]:
    """从一条 ``session.messages`` 消息中提取展示元数据；非子代理消息返回 None。"""
    if not isinstance(msg, dict):
        return None
    if msg.get("_subagent_quote") and isinstance(msg.get("_quote_meta"), dict):
        meta = dict(msg["_quote_meta"])
        if meta.get("body"):
            meta["body"] = visible_reply(str(meta["body"])) or "无执行结果"
        return meta
    event = msg.get("_hook_event")
    has_envelope = isinstance(msg.get("_subagent_mail"), dict)
    if event not in QUOTE_HOOK_EVENTS and not has_envelope:
        return None
    direct = clean_quote_envelope(msg.get("_subagent_mail"))
    if direct is not None:
        return direct

    from .message_content import content_to_text  # 延迟导入避免模块循环

    text = content_to_text(msg.get("content", "")).replace("\r\n", "\n")
    if "-hook>" in text:
        text = re.sub(r"<[^>]*-hook>(.*?)</[^>]*-hook>", r"\1", text, flags=re.DOTALL)
    text = text.strip()
    if not text:
        text = str(msg.get("_subagent_mail", {}).get("body") or "").strip() if has_envelope else ""
    if not text:
        return None
    default_kind = "final" if event == "SubAgentFinished" else "report"
    m = _LEGACY_TITLE.match(text)
    if not m:
        return {
            "kind": default_kind,
            "label": "子代理",
            "body": visible_reply(text) or "无执行结果",
            "prompt": "",
            "thread_id": "",
            "turn_id": "",
            "agent": "",
            "event_id": str(msg.get("_delivery_id") or ""),
            "terminal": "",
        }
    title = m.group(1)
    kind = {"子代理任务完成": "final", "子代理提问": "question"}.get(title, "report")
    label = (m.group(2) or "").strip() or "子代理"
    rest = (m.group(3) or "").strip()
    thread_id, turn_id, prompt, body = "", "", "", ""
    tid_m = _LEGACY_THREAD.search(rest)
    if tid_m:
        thread_id, turn_id = tid_m.group(1), tid_m.group(2)
        head_part, _, tail_part = rest.partition(tid_m.group(0))
        prompt = head_part.strip()
        # 只检查首行，长回复正文不拆行再拼接。
        end = tail_part.find("\n")
        if end >= 0:
            if tail_part.find("subagent_thread", 0, end) >= 0 and tail_part.find("请用", 0, end) >= 0:
                tail_part = tail_part[end + 1 :]
        elif "subagent_thread" in tail_part:
            idx = tail_part.find("回答。")
            if idx >= 0:
                tail_part = tail_part[idx + len("回答。") :]
        body = tail_part.lstrip("。 \n").strip()
    else:
        task_m = _LEGACY_TASK_ID.search(rest)
        if task_m:
            head_part = rest[: task_m.start()].strip()
            tail_part = rest[task_m.end() :].lstrip("\n")
            if "\n执行结果" in tail_part or "执行结果" in tail_part:
                prompt = head_part
                body = re.sub(r"^执行结果\s*[:：]\s*", "", tail_part).strip()
            else:
                # 「子代理任务完成: ✅ [label] (id:...) body正文在同一行」的罕见写法
                prompt = ""
                body = (rest[: task_m.start()] + tail_part).strip()
                body = re.sub(r"^执行结果\s*[:：]\s*", "", body).strip()
        else:
            first_nl = rest.find("\n")
            tail_part = rest if first_nl < 0 else rest[first_nl + 1 :]
            body = tail_part
        body = re.sub(r"^执行结果\s*[:：]\s*", "", body).strip()
    return {
        "kind": kind,
        "label": label,
        "body": visible_reply(body or rest) or "无执行结果",
        "prompt": prompt,
        "thread_id": thread_id,
        "turn_id": turn_id,
        "agent": label,
        "event_id": str(msg.get("_delivery_id") or ""),
        "terminal": "",
    }


def public_delivery(message: dict, *, queued: bool = False) -> dict | None:
    """为实时通知和重连快照提供相同的回信数据，不转发模型指令或内部钩子。"""
    if message.get("_hook_event") not in QUOTE_HOOK_EVENTS and not message.get("_subagent_mail"):
        return None
    meta = extract_quote_meta(message)
    if not meta:
        return None
    delivery_id = str(message.get("_delivery_id") or meta.get("event_id") or "")
    delivery = {"delivery_id": delivery_id, "mail": meta}
    envelope = message.get("_subagent_mail")
    if queued or (isinstance(envelope, dict) and envelope.get("pending")):
        delivery["pending"] = True
        placement = "pending"
    elif meta.get("starts_reply"):
        placement = "start"
    elif meta.get("reply_group"):
        placement = "group"
    else:
        placement = "inline"
    return {**delivery, "version": 1, "placement": placement}


def make_quote_projection(meta: Dict[str, Any], msg: Dict[str, Any]) -> Dict[str, Any]:
    """生成插入 assistant 批次的展示占位（不进入 session.messages，不被上下文序列化）。"""
    return {
        "role": "assistant",
        "content": "",
        "_subagent_quote": True,
        "_quote_meta": meta,
        "timestamp": str(msg.get("timestamp") or ""),
        "_quote_delivery_id": str(msg.get("_delivery_id") or meta.get("event_id") or ""),
    }


def apply_delivery_to_session(session: Any, payload: Dict[str, Any]) -> bool:
    """把由 hook 通道投递成功的子代理消息落入目标 session.messages（按 delivery_id 幂等）。

    不经过 user hooks、不生成 _turn_id（保持内部投递身份，不占用户轮次）。
    ``ModelExchange._append_injected_messages_transactional`` 消费同一队列时会识别
    已存在的 ``_delivery_id`` 跳过在会话列表中的重复追加，但仍把它写入 API 缓存喂给模型。
    """
    if not isinstance(session, dict) and session is None:
        return False
    if not isinstance(payload, dict):
        return False
    delivery_id = str(payload.get("_delivery_id") or "").strip()
    content = payload.get("content", "")
    if not delivery_id:
        return False
    messages = getattr(session, "messages", None)
    if isinstance(messages, list):
        for m in messages:
            if (
                isinstance(m, dict)
                and str(m.get("_delivery_id") or "") == delivery_id
                and m.get("_hook_injected") is True
            ):
                return False
    if hasattr(session, "add_user_message"):
        kwargs: Dict[str, Any] = {
            "_hook_event": str(payload.get("_hook_event") or "SubAgentMessage"),
            "_delivery_id": delivery_id,
            "_hook_injected": True,
        }
        content, mail = public_mail_content(content, payload.get("_subagent_mail"))
        meta = clean_quote_envelope(mail)
        if meta is not None:
            kwargs["_subagent_mail"] = meta
        session.add_user_message(content, **kwargs)
        return True
    return False
