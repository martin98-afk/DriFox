"""仅在同一进程内为已完成的工具组还原宿主固定反馈。永不保存对话或插件原文。"""

from collections import OrderedDict
from threading import Lock

from ...contracts.context_policy import prefix_digests
from ..context.request import _split_steering
from ..conversation.message_content import counts_as_session_input
from .runtime_audit import fingerprint

_lock = Lock()
_recent = OrderedDict()
_MAX_SESSIONS = 32
_MAX_NOTES = 24


def _scope(worker):
    if (
        not worker.session_id
        or getattr(worker, "runtime_isolated", False)
        or getattr(worker, "runtime_temporary", False)
    ):
        return None
    cfg = worker.llm_config or {}
    route = [cfg.get(k) for k in ("config_id", "模型名称", "model", "API_URL", "服务商", "provider_name", "transport")]
    return fingerprint([worker.session_id, route, worker.tools])


def remember_feedback(worker, messages):
    # 只有显式标记的固定模板可以进入缓存。插件同名、授权、拒绝、工具推荐、动态指令均不采集。
    if not any(m.get("_fixed_feedback") and not m.get("_historical") for m in messages):
        return
    if not (key := _scope(worker)):
        return
    history, notes = _split_steering(messages)
    groups = {}
    for offset, note in notes:
        if (
            0 < offset < len(history)
            and history[offset - 1].get("role") == "tool"
            and history[offset].get("role") == "assistant"
        ):
            groups.setdefault(offset, []).append(note)
    groups = {
        index: tuple(m["content"] for m in batch)
        for index, batch in groups.items()
        if all(m.get("_fixed_feedback") and len(m["content"]) <= 512 for m in batch)
    }
    if not groups:
        return
    # 从最早的组开始保留，超出上限时不挤掉旧前缀。
    remaining = _MAX_NOTES
    for index, batch in list(groups.items()):
        remaining -= len(batch)
        if remaining < 0:
            del groups[index]
    # 校验到下一条助手消息，删除、编辑、截断或分支均不能把旧反馈挂到新回答前。
    digests = prefix_digests(history, {i + 1 for i in groups})
    with _lock:
        _recent[key] = [(i, digests[i + 1], batch) for i, batch in groups.items()]
        _recent.move_to_end(key)
        while len(_recent) > _MAX_SESSIONS:
            _recent.popitem(last=False)


def restore_feedback(worker, history):
    """仅恢复到下一次真实追问之前。仍走正常的预算、压缩、必需过滤和协议序列化。"""
    if not (key := _scope(worker)):
        return history
    with _lock:
        saved = _recent.get(key)
    if not saved or any(m.get("_turn_steering") for m in history):
        return history
    last = next((i for i in reversed(range(len(history))) if counts_as_session_input(history[i])), -1)
    digests = prefix_digests(history, {i + 1 for i, _, _ in saved if i < last})
    result = history
    for i, expected, batch in reversed(saved):
        if digests.get(i + 1) != expected:
            continue
        if result is history:
            result = list(history)
        result[i:i] = [
            {"role": "user", "content": text, "_turn_steering": True, "_fixed_feedback": True, "_historical": True}
            for text in batch
        ]
    return result
