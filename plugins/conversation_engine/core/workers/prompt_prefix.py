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
    thinking: int | None = None
    breakpoints: int | None = None


_lock = threading.Lock()
_recent: OrderedDict[int, Prefix] = OrderedDict()
_MAX_SESSIONS = 32
_MAX_ITEMS = 4096


def _fingerprint(value) -> int:
    # 进程随机化的 bytes hash，按实际键序比较。原始 JSON 随本次调用释放。
    return hash(orjson.dumps(value))


def _anthropic_inputs(tools, system, messages):
    # 断点可移动，也可能在兼容重发时被移除。只剔除块自身的标记，保留工具参数中的同名字段。
    count = 0

    def unmark(blocks):
        nonlocal count
        clean = blocks
        if isinstance(blocks, list):
            for i, block in enumerate(blocks):
                if isinstance(block, dict) and "cache_control" in block:
                    if clean is blocks:
                        clean = blocks.copy()
                    clean[i] = {k: v for k, v in block.items() if k != "cache_control"}
                    count += 1
        return clean

    tools, system = unmark(tools), unmark(system)
    history = []
    for item in messages:
        if isinstance(item, dict):
            blocks = item.get("content")
            clean = unmark(blocks)
            if clean is not blocks:
                item = {**item, "content": clean}
        history.append(_fingerprint(item))
    return tools, system, tuple(history), count


def snapshot(protocol: str, config: dict, body: dict) -> Prefix:
    from .prompt_shape import History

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
    tools, system = value("tools"), value("system")
    sample = items[first : first + _MAX_ITEMS]
    thinking = breakpoints = None
    if protocol == "anthropic_messages":
        tools, system, history, count = _anthropic_inputs(tools, system, sample)
        # 截断样本可能没有包含末尾的断点，省略计数以免误报已关闭缓存。
        if len(sample) == len(items) - first:
            breakpoints = count
        thinking = _fingerprint((value("thinking"), (value("output_config") or {}).get("effort")))
    else:
        history = tuple(_fingerprint(item) for item in sample)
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
        _fingerprint((tools, value("tool_choice"))),
        _fingerprint((system, value("instructions"), items[:first])),
        History(history, sample),
        len(items) - first,
        time.monotonic(),
        thinking,
        breakpoints,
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
    details: dict = {"breakpoints": current.breakpoints} if current.breakpoints is not None else {}
    if previous is None:
        return {"change": "first", **details}

    shared = 0
    for old, new in zip(previous.history, current.history):
        if old != new:
            break
        shared += 1
    changes = [name for name in ("route", "tools", "system") if getattr(previous, name) != getattr(current, name)]
    if previous.thinking is not None and current.thinking is not None and previous.thinking != current.thinking:
        changes.append("thinking")
    if shared < min(previous.length, _MAX_ITEMS) or current.length < previous.length:
        changes.append("history")
        for key_name, sample in (("old_kind", previous), ("new_kind", current)):
            kinds = getattr(sample.history, "kinds", ())
            if shared < len(kinds):
                details[key_name] = kinds[shared]
            elif shared == sample.length:
                details[key_name] = "end"
    elif previous.length > _MAX_ITEMS:
        changes.append("partial")
    return {
        "change": "+".join(changes) or ("append" if current.length > previous.length else "same"),
        "shared": shared,
        "previous": previous.length,
        "interval_s": round(current.sent - previous.sent, 1),
        **details,
    }
