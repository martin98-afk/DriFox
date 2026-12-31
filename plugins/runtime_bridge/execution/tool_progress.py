"""按单轮工具调用和实际返回内容识别无进展，独立于历史压缩和调用 ID。"""

from hashlib import sha256
import time
from typing import Dict, Optional

import orjson


class ToolProgress:
    """只保留上一组摘要，允许并行工具调换完成顺序。"""

    def __init__(self):
        self._previous = ()
        self._tool_phase_marks = {}
        self.rounds = 0
        self._failures = {}

    def failure_limit(self, results):
        """按工具注册项选择性统计本轮失败。参数变化不能让反复重写的交接绕开防重。"""
        for result in results or ():
            if result.get("success") is not False or not (name := result.get("name")):
                continue
            from ..dependencies import tools_registry

            entry = tools_registry().get(name)
            limit = (entry.metadata or {}).get("max_failures_per_turn") if entry else None
            if type(limit) is not int or limit <= 0:
                continue
            count = self._failures[name] = self._failures.get(name, 0) + 1
            if count >= limit:
                return f"{entry.cn_name or name}本轮已失败 {count} 次，已停止自动重试。请查看最后一次工具结果。"
        return ""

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
        except TypeError, AttributeError, UnicodeError:
            # 插件的非 JSON 对象不能可靠比较，不阻塞正常结果持久化。
            current = ()
        self.rounds = self.rounds + 1 if current and current == self._previous else int(bool(current))
        self._previous = current
        return self.rounds

    def start(self, tool_call_id: str) -> None:
        """工具进入执行流程（emit tool_call_started 时打点）。"""
        if not tool_call_id:
            return
        if len(self._tool_phase_marks) > 500:  # 长会话防膨胀
            self._tool_phase_marks.clear()
        self._tool_phase_marks[tool_call_id] = {"t0": time.monotonic()}

    def started_at(self, tool_call_id: str) -> float | None:
        """供本机界面恢复执行时钟，读取不消费阶段打点。"""
        return self._tool_phase_marks.get(tool_call_id, {}).get("t0")

    def mark(self, tool_call_id: str, phase: str) -> None:
        """记录阶段完成时刻：``perm``（权限检查结束）/ ``exec``（工具执行结束）。"""
        marks = self._tool_phase_marks.get(tool_call_id)
        if marks is None:
            return
        marks[phase] = time.monotonic()

    def finish(self, tool_call_id: str) -> Optional[Dict[str, float]]:
        """取出并消费该工具的阶段耗时（毫秒）。

        - ``perm``：进入工具 → 权限检查结束（**含用户点确认的等待**）
        - ``exec``：权限结束 → 工具返回
        - ``total``：进入工具 → 结果构建
        - ``other``：total − perm − exec（参数解析 / 结果序列化等杂项）
        """
        marks = self._tool_phase_marks.pop(tool_call_id, None)
        if not marks:
            return None
        t0 = marks.get("t0")
        if t0 is None:
            return None
        perm_end = marks.get("perm")
        exec_end = marks.get("exec")
        now = time.monotonic()
        phases: Dict[str, float] = {}
        prev = t0
        for key, end in (("perm", perm_end), ("exec", exec_end)):
            if end is None:
                continue
            phases[key] = round(max(0.0, end - prev) * 1000, 1)
            prev = end
        total = round(max(0.0, now - t0) * 1000, 1)
        phases["total"] = total
        spent = sum(v for k, v in phases.items() if k != "total")
        phases["other"] = round(max(0.0, total - spent), 1)
        return phases
