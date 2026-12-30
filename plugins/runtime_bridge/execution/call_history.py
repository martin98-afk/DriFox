"""比较历史工具请求，与本轮基于结果判断进展的 ToolProgress 分离。"""

import hashlib
import json as stdjson
import re
from functools import lru_cache
from typing import Dict, List, Optional


def _normalize_json_whitespace(s: str) -> str:
    """标准化 tool_call arguments 的装饰性空白（模块级私有辅助）。

    注意：这里必须用标准库 json（stdjson），不能用模块级 orjson ——
    orjson.dumps 无 ensure_ascii/separators 参数，且行为与 stdjson 不同。
    """
    try:
        obj = stdjson.loads(s)
        return stdjson.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except Exception:
        # 退化：去掉所有空白（包括换行/制表）
        return re.sub(r"\s+", "", s)


@lru_cache(maxsize=256)
def _cached_tool_part(name: str, args: str, single: bool) -> str:
    # 单调用只缓存最终签名，多调用仍需按完整字符串排序。
    part = f"{name}|{_normalize_json_whitespace(args)}"
    return hashlib.sha256(part.encode("utf-8")).hexdigest() if single else part


class CallHistory:
    _TOOL_LOOP_THRESHOLD = 3

    @staticmethod
    def _detect_repetitive_tool_loop(messages: List[Dict]) -> Optional[Dict]:
        """
        检测消息列表中最近 N 轮的 assistant tool_calls 是否完全一致（即陷入循环）。

        Qwen/DashScope 服务端会拒绝"连续多轮相同 (name, arguments) 的工具调用"。
        同样的请求序列重试仍会被拒，所以必须在客户端主动检测并终止。

        判断标准（与 qwen 服务端语义对齐）：
        - 比较**内容**：`tool_name` + `arguments`（注意：不是 tool_call_id，id 每轮新生成）
        - 比较**轮次**：连续 N 轮 assistant 消息中，如果 tool_calls 签名（按 name+args 排序后
          拼接的 sha256）完全相同 → 触发循环
        - 中间插入任何**不同的** tool_call → 重置计数（不要求与上一轮完全相同才算重复）

        Args:
            messages: 即将发给 API 的完整消息列表（已 consolidate）

        Returns:
            None 表示未检测到循环；
            Dict 表示检测到循环，含 {"rounds": int, "signature": str,
                                       "tool_calls": List[Dict]} 用于构造友好提示。
        """
        threshold = CallHistory._TOOL_LOOP_THRESHOLD

        # 从后往前扫，收集最近的 assistant 消息（含 tool_calls 的）
        recent_assistants: List[Dict] = []
        for msg in reversed(messages):
            if msg.get("role") != "assistant":
                continue
            tool_calls = msg.get("tool_calls")
            if not tool_calls:
                # 普通文本消息不算轮次，跳过（继续往前找）
                continue
            recent_assistants.append(msg)
            if len(recent_assistants) >= threshold:
                break

        if len(recent_assistants) < threshold:
            return None

        # 保留轮数不足时零计算的路径，出现不同签名即可排除循环。
        tool_calls = recent_assistants[0]["tool_calls"]
        signature = CallHistory._compute_tool_call_signature(tool_calls)
        for msg in recent_assistants[1:]:
            if CallHistory._compute_tool_call_signature(msg["tool_calls"]) != signature:
                return None
        return {"rounds": threshold, "signature": signature, "tool_calls": tool_calls}

    @staticmethod
    def _compute_tool_call_signature(tool_calls: List[Dict]) -> str:
        """
        计算一轮 tool_calls 的稳定签名。

        排序后再 hash，避免 list 顺序差异导致误判。
        arguments 是字符串，标准化空白后再用：
        - 去除 JSON token（`{}` `,` `:` `"`）周围的装饰性空格
        - 但保留字符串 value 内部的空格（如 "hello world"）

        短参数按最近使用顺序淘汰，长参数不进入全局缓存。
        """
        parts = []
        single = len(tool_calls) == 1
        for tc in tool_calls:
            func = tc.get("function") or {}
            name = (func.get("name") or "").strip()
            raw = func.get("arguments") or ""
            args = raw.strip() if isinstance(raw, str) else stdjson.dumps(raw, sort_keys=True, default=str)
            if len(args) <= 8192 and len(name) <= 256:
                part = _cached_tool_part(name, args, single)
                if single:
                    return part
            else:
                part = f"{name}|{_normalize_json_whitespace(args)}"
            parts.append(part)
        parts.sort()
        # 逐项编码，避免同时持有整批拼接文本及其 UTF-8 副本。
        digest = hashlib.sha256()
        for i, part in enumerate(parts):
            if i:
                digest.update(b"\n")
            digest.update(part.encode("utf-8"))
        return digest.hexdigest()
