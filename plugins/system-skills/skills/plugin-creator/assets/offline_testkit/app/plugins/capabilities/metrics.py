"""只保存聚合数字。采样键由宿主指定，绝不保留插件、参数、异常栈或窗口。"""

from collections import OrderedDict
from threading import Lock

_lock = Lock()
_samples: OrderedDict[tuple[str, str], dict] = OrderedDict()
_LIMIT = 512


def record(plugin: str, operation: str, elapsed_ns: int, state: str = "ok") -> None:
    key = (plugin, operation)
    with _lock:
        item = _samples.get(key)
        if item is None:
            if len(_samples) >= _LIMIT:
                _samples.popitem(last=False)
            item = _samples[key] = {"calls": 0, "total_ns": 0, "max_ns": 0, "over_6ms": 0}
        else:
            _samples.move_to_end(key)
        item["calls"] += 1
        item["total_ns"] += elapsed_ns
        item["max_ns"] = max(elapsed_ns, item["max_ns"])
        item["over_6ms"] += elapsed_ns > 6_000_000
        item[state] = item.get(state, 0) + 1


def snapshot(plugin: str = "") -> list[dict]:
    with _lock:
        return [
            {"plugin": name, "operation": op, **item}
            for (name, op), item in _samples.items()
            if not plugin or plugin == name
        ]
