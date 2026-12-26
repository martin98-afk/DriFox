"""按单轮工具调用和实际返回内容识别无进展，独立于历史压缩和调用 ID。"""

from hashlib import sha256

import orjson


class ToolProgress:
    """只保留上一组摘要，允许并行工具调换完成顺序。"""

    def __init__(self):
        self._previous = ()
        self.rounds = 0

    @staticmethod
    def _digest(result):
        # 在落盘或截断前比较，忽略轮次、耗时、工具调用 ID 等瞬态字段。
        metadata = (result.get("name"), result.get("arguments"), result.get("success"))
        digest = sha256(orjson.dumps(metadata, option=orjson.OPT_SORT_KEYS))
        content = result.get("content")
        if isinstance(content, str):
            digest.update(b"s")
            digest.update(content.encode("utf-8"))
        else:
            digest.update(orjson.dumps(content, option=orjson.OPT_SORT_KEYS))
        return digest.digest()

    def record(self, results):
        try:
            current = tuple(sorted(self._digest(result) for result in results))
        except (TypeError, AttributeError, UnicodeError):
            # 插件的非 JSON 对象不能可靠比较，不阻塞正常结果持久化。
            current = ()
        self.rounds = self.rounds + 1 if current and current == self._previous else int(bool(current))
        self._previous = current
        return self.rounds
