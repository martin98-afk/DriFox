"""SDK 对象和协议字典共用的输入缓存读取量解析。"""

from typing import Any


def field_value(obj: Any, key: str, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def cache_read_tokens(usage: Any) -> int | None:
    """优先标准明细，显式零有效。缺字段、空值、非法计数不视为未命中。"""
    for obj, key in (
        (field_value(usage, "prompt_tokens_details"), "cached_tokens"),
        (field_value(usage, "input_tokens_details"), "cached_tokens"),
        (usage, "prompt_cache_hit_tokens"),
        (usage, "cache_read_input_tokens"),
        (usage, "cached_tokens"),
    ):
        value = field_value(obj, key)
        if type(value) is int and value >= 0:
            return value
        if isinstance(value, str) and len(value) <= 20 and value.isdecimal():
            return int(value)
    return None
