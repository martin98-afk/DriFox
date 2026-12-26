"""比较主会话相邻两次有用量回执的协议输入。仅保留进程内指纹。"""

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass

import orjson


@dataclass(frozen=True, slots=True)
class Prefix:
    route: int
    tools: int
    system: int
    history: tuple[int, ...]
    length: int
    sent: float


_lock = threading.Lock()
_recent: OrderedDict[int, Prefix] = OrderedDict()
_MAX_SESSIONS = 32
_MAX_ITEMS = 4096


def _fingerprint(value) -> int:
    # 进程随机化的 bytes hash，按实际键序比较。原始 JSON 随本次调用释放。
    return hash(orjson.dumps(value))


def _anthropic_message_fingerprint(item) -> int:
    # 缓存断点随末条消息移动。只剔除块自身的标记，保留工具参数中的同名字段。
    blocks = item.get("content") if isinstance(item, dict) else None
    if isinstance(blocks, list) and any(isinstance(b, dict) and "cache_control" in b for b in blocks):
        item = dict(item)
        item["content"] = [
            {k: v for k, v in block.items() if k != "cache_control"}
            if isinstance(block, dict) and "cache_control" in block
            else block
            for block in blocks
        ]
    return _fingerprint(item)


def snapshot(protocol: str, config: dict, body: dict) -> Prefix:
    extra = body.get("extra_body") or {}

    def value(key):
        return extra.get(key, body.get(key))

    items = value("input") if protocol == "openai_responses" else value("messages")
    if not isinstance(items, list):
        items = [items] if items is not None else []
    # Chat 系统指令在 messages 开头，其他协议在独立字段中。
    first = 0
    while first < len(items) and isinstance(items[first], dict) and items[first].get("role") in ("system", "developer"):
        first += 1
    fingerprint = _anthropic_message_fingerprint if protocol == "anthropic_messages" else _fingerprint
    route = (
        protocol,
        value("model"),
        config.get("config_id"),
        config.get("API_URL"),
        config.get("服务商"),
        config.get("provider_name"),
    )
    return Prefix(
        _fingerprint(route),
        _fingerprint((value("tools"), value("tool_choice"))),
        _fingerprint((value("system"), value("instructions"), items[:first])),
        tuple(fingerprint(item) for item in items[first : first + _MAX_ITEMS]),
        len(items) - first,
        time.monotonic(),
    )


def compare_and_store(session_id: str, current: Prefix) -> dict:
    """只提交成功请求，失败重试不能替换上个比较基准。"""
    key = hash(session_id)
    with _lock:
        previous = _recent.get(key)
        if previous is not None and current.sent < previous.sent:
            return {"change": "out_of_order"}
        _recent[key] = current
        _recent.move_to_end(key)
        if len(_recent) > _MAX_SESSIONS:
            _recent.popitem(last=False)
    if previous is None:
        return {"change": "first"}

    shared = 0
    for old, new in zip(previous.history, current.history):
        if old != new:
            break
        shared += 1
    changes = [name for name in ("route", "tools", "system") if getattr(previous, name) != getattr(current, name)]
    if shared < min(previous.length, _MAX_ITEMS) or current.length < previous.length:
        changes.append("history")
    elif previous.length > _MAX_ITEMS:
        changes.append("partial")
    return {
        "change": "+".join(changes) or ("append" if current.length > previous.length else "same"),
        "shared": shared,
        "previous": previous.length,
        "interval_s": round(current.sent - previous.sent, 1),
    }
