"""比较主会话相邻两次有用量回执的协议输入。仅保留进程内指纹。"""

import struct
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import cast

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


# 诊断仍向调用方返回完整的指纹元组。仅跨请求保存的基线改为连续字节，
# 避免 32 × 4096 个 Python 整数和角色字符串常驻。
_KINDS = ("other", "assistant", "user", "system", "developer", "tool_call", "tool_result", "reasoning", "context_tag")
_KIND_ID = {kind: i for i, kind in enumerate(_KINDS)}


@dataclass(frozen=True, slots=True, repr=False)
class _Baseline:
    route: int
    tools: int
    system: int
    history: bytes
    kinds: bytes | tuple[str, ...]
    length: int
    sent: float
    thinking: int | None


def _compact(sample: Prefix) -> _Baseline:
    history = sample.history
    # hash() 的结果为有符号 Py_ssize_t，保留全部位。类别不参与前缀比较。
    hashes = struct.pack(f"={len(history)}q", *history)
    labels = getattr(history, "kinds", ())
    try:
        kinds = bytes(map(_KIND_ID.__getitem__, labels))
    except KeyError:
        # 分步热更新时，消息分类器可能比当前编码表多一种类别。仍报告原类别。
        kinds = tuple(labels)
    return _Baseline(
        sample.route, sample.tools, sample.system, hashes, kinds, sample.length, sample.sent, sample.thinking
    )


def _shared_items(old: bytes, new: bytes) -> int:
    # 绝大多数请求只在末尾增加消息。先整段比较，变更才需要逐项定位。
    if len(new) < len(old):
        old, new = new, old
    if not new.startswith(old):
        for i, (a, b) in enumerate(zip(memoryview(old).cast("q"), memoryview(new).cast("q"))):
            if a != b:
                return i
    return len(old) // 8


_lock = threading.Lock()
_recent: OrderedDict[int, _Baseline | Prefix] = OrderedDict()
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
        history = tuple(map(_fingerprint, sample))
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
    baseline = _compact(current)
    with _lock:
        previous = _recent.get(key)
        if previous is not None and current.sent < previous.sent:
            return {"change": "out_of_order"}
        _recent[key] = baseline
        _recent.move_to_end(key)
        if len(_recent) > _MAX_SESSIONS:
            _recent.popitem(last=False)
    details: dict = {"breakpoints": current.breakpoints} if current.breakpoints is not None else {}
    if previous is None:
        return {"change": "first", **details}

    # 热更新时兼容尚未替换的旧基线。
    if isinstance(previous, Prefix) or not isinstance(previous.history, bytes):
        # 旧模块构造的 Prefix 不一定与当前类同一身份。
        previous = _compact(cast(Prefix, previous))
    shared = _shared_items(previous.history, baseline.history)
    changes = [name for name in ("route", "tools", "system") if getattr(previous, name) != getattr(current, name)]
    if previous.thinking is not None and current.thinking is not None and previous.thinking != current.thinking:
        changes.append("thinking")
    if shared < min(previous.length, _MAX_ITEMS) or current.length < previous.length:
        changes.append("history")
        for key_name, sample in (("old_kind", previous), ("new_kind", baseline)):
            if shared < len(sample.kinds):
                kind = sample.kinds[shared]
                details[key_name] = _KINDS[kind] if isinstance(kind, int) else kind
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
