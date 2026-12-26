"""上下文处理的展示事件。仅保留操作类别、模型名和计量，不复制摘要、工具输出或异常。"""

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


def clean_activity(item: object) -> dict:
    if not isinstance(item, dict):
        return {}
    kind = item.get("kind")
    if not isinstance(kind, str) or kind not in TITLES:
        return {}
    result: dict = {"kind": kind}
    model = item.get("model")
    if kind in ("running", "model") and isinstance(model, str) and re.fullmatch(r"[\w.:/@+ -]{1,100}", model):
        result["model"] = model
    for key in ("before", "after", "messages", "chars", "seconds"):
        value = item.get(key)
        if type(value) is int and 0 <= value < 2**53:
            result[key] = value
    return result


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
    stats = checkpoint.get("pipeline_stats")
    for stat in stats if isinstance(stats, list) else ():
        if isinstance(stat, dict) and stat.get("tier_id") == "codex_compact" and stat.get("saved_tokens"):
            event.update(before=stat.get("before_tokens"), after=stat.get("after_tokens"))
    return clean_activity(event)


def activity_label(event: dict) -> str:
    fields = [TITLES[event["kind"]]]
    if event.get("model"):
        fields.append(event["model"])
    if "before" in event and "after" in event:
        fields.append(f"约 {event['before']:,} → {event['after']:,} tokens")
    if event.get("chars"):
        fields.append(f"减少 {event['chars']:,} 字符")
    if event.get("seconds"):
        fields.append(f"{event['seconds']} 秒")
    return " · ".join(fields)
