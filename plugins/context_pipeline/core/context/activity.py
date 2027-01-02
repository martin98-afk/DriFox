"""上下文处理的展示事件。仅保留操作类别、模型名、计量、交接正文与模型摘要正文，不复制工具输出或异常。"""

from __future__ import annotations

import re

TITLES = {
    "running": "正在压缩上下文 · 生成摘要",
    "model": "上下文已压缩 · 模型摘要",
    "local": "上下文已压缩 · 本地摘录",
    "fallback": "模型摘要未采用，已用本地摘录",
    "window": "已调整历史保留范围",
    "tools": "已精简工具输出",
    "handoff": "新会话已收到交接记录",
    "interrupted": "上下文压缩已中断",
}


SUMMARY_FAILURE_LABELS = {
    "output_limit": "摘要达到输出上限",
    "unavailable": "压缩模型不可用",
    "transient_provider": "摘要服务暂时不可用",
    "provider_rejected": "服务商拒绝了摘要请求",
    "summary_request_too_large": "摘要请求超出容量",
    "provider_error": "摘要服务异常",
    "transport": "摘要连接中断或超时",
    "invalid_response": "未收到完整摘要",
    "unknown": "模型摘要未采用",
}

TRIGGER_DETAILS = {
    "tool_history": "已达到工具历史压缩线，提前整理对话。",
    "budget": "历史用量达到本次请求的可用输入上限。",
    "window": "上下文用量达到自动压缩线。",
}

_HANDOFF_DOC_START = "<!-- dfx-handoff-start -->"
_HANDOFF_DOC_END = "<!-- dfx-handoff-end -->"
_HANDOFF_PREFIX_END = "列表序号仅用于排序。\n\n"
_HANDOFF_SOURCE_TAIL = "\n\n（源会话 ID："


def handoff_content_from_message(message: object) -> str:
    """读取交接注入消息的交接正文；旧消息缺 _handoff_content 时从钩子正文提取。"""
    if not isinstance(message, dict):
        return ""
    content = message.get("_handoff_content")
    if isinstance(content, str) and content.strip():
        return content
    raw = message.get("content")
    if not isinstance(raw, str):
        return ""
    start = raw.find("<session-start-hook>")
    end = raw.find("</session-start-hook>")
    if start < 0 or end < 0 or end <= start:
        return ""
    body = raw[start + len("<session-start-hook>") : end].strip("\n")
    mark_start = body.find(_HANDOFF_DOC_START)
    if mark_start >= 0:
        mark_end = body.find(_HANDOFF_DOC_END, mark_start + len(_HANDOFF_DOC_START))
        if mark_end > mark_start:
            return body[mark_start + len(_HANDOFF_DOC_START) : mark_end].strip()
    # 兼容旧版注入：按固定前缀与源会话尾注裁剪；插件改文案时优先依赖上面的标记。
    idx = body.find(_HANDOFF_PREFIX_END)
    if idx >= 0:
        body = body[idx + len(_HANDOFF_PREFIX_END) :]
    else:
        heading = body.find("## ")
        if heading > 0:
            body = body[heading:]
    tidx = body.rfind(_HANDOFF_SOURCE_TAIL)
    if tidx >= 0:
        body = body[:tidx]
    return body.strip()


def clean_activity(item: object) -> dict:
    if not isinstance(item, dict):
        return {}
    kind = item.get("kind")
    if not isinstance(kind, str) or kind not in TITLES:
        return {}
    result: dict = {"kind": kind}
    if kind in ("handoff", "model"):
        content = item.get("content")
        if isinstance(content, str) and content.strip():
            result["content"] = content
    model = item.get("model")
    if kind in ("running", "model") and isinstance(model, str) and re.fullmatch(r"[\w.:/@+ -]{1,100}", model):
        result["model"] = model
    reason = item.get("reason")
    if kind == "fallback" and isinstance(reason, str) and reason in SUMMARY_FAILURE_LABELS:
        result["reason"] = reason
    trigger = item.get("trigger")
    if kind in ("model", "local", "fallback", "window") and isinstance(trigger, str) and trigger in TRIGGER_DETAILS:
        result["trigger"] = trigger
    for key in ("before", "after", "messages", "chars", "seconds"):
        value = item.get(key)
        if type(value) is int and 0 <= value < 2**53:
            result[key] = value
    return result


def _summary_content(checkpoint: dict) -> str:
    """取出模型摘要正文（去掉内部前缀与原文证据）。"""
    message = checkpoint.get("summary_message")
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if not isinstance(content, str):
        return ""
    start = message.get("_excerpt_length")
    end = message.get("_evidence_length")
    if not (
        isinstance(start, int) and not isinstance(start, bool)
        and isinstance(end, int) and not isinstance(end, bool)
        and 0 <= start <= len(content)
        and 0 <= end <= len(content) - start
    ):
        return ""
    content = content[start : len(content) - end if end else len(content)]
    return content.strip()


def checkpoint_activity(previous: dict, checkpoint: dict, attempted: bool) -> dict:
    """只报告新投影。用量校准、重放和清除旧检查点不算压缩。"""
    if not checkpoint.get("active"):
        return {}
    state = checkpoint.get("state") or {}
    changed = any(
        checkpoint.get(key) != previous.get(key)
        for key in ("prefix_digest", "cutoff_index", "summary_message", "users", "policy")
    )
    if changed and checkpoint.get("prefix_digest"):
        method = state.get("summary_method")
        if method == "model":
            kind = "model"
        elif method == "local":
            kind = "fallback" if attempted or state.get("summary_fallback") else "local"
        else:
            kind = "window"
    elif checkpoint.get("clips") and checkpoint.get("clips") != previous.get("clips"):
        kind = "tools"
    else:
        return {}
    event = {"kind": kind, "model": state.get("summary_model")}
    if kind != "tools":
        event["messages"] = state.get("summarized_count")
        event["trigger"] = state.get("trigger")
        event["reason"] = state.get("summary_failure_reason")
    if kind == "model":
        summary_content = _summary_content(checkpoint)
        if summary_content:
            event["content"] = summary_content
    stats = checkpoint.get("pipeline_stats")
    for stat in stats if isinstance(stats, list) else ():
        if isinstance(stat, dict) and stat.get("tier_id") == "codex_compact" and stat.get("saved_tokens"):
            event.update(before=stat.get("before_tokens"), after=stat.get("after_tokens"))
    return clean_activity(event)


def activity_label(event: dict) -> str:
    title = TITLES[event["kind"]]
    reason = event.get("reason")
    if event["kind"] == "fallback" and isinstance(reason, str) and reason in SUMMARY_FAILURE_LABELS:
        title = f"{SUMMARY_FAILURE_LABELS[reason]}，已用本地摘录"
    fields = [title]
    if event.get("model"):
        fields.append(event["model"])
    if "before" in event and "after" in event:
        fields.append(f"约 {event['before']:,} → {event['after']:,} tokens")
    if event.get("chars"):
        fields.append(f"减少 {event['chars']:,} 字符")
    if event.get("seconds"):
        fields.append(f"{event['seconds']} 秒")
    return " · ".join(fields)



def token_breakdown(total, limit, active, summary):
    """An early compaction result may exceed the API total. Never display negative input."""
    from ...dependencies import base_tokens

    summary_tokens = 0
    if active and isinstance(summary, dict):
        summary_tokens = min(total, max(0, base_tokens.per_message_tokens(summary)))
    return min(100, int(total * 100 / limit)), total - summary_tokens, summary_tokens
