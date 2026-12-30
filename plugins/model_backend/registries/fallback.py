from typing import Any, Dict, List
from ..contracts.message_serializer import SerializeContext, SerializeResult


class BuiltInPassthroughSerializer:
    """内置兜底序列化器 — 不做协议特判；serialize 透传 messages，responses 形态返回空。

    行为差异（与 openai 默认实现）：
    - 不区分 vision/tools/responses API 特判
    - 多模态图像/工具调用块直接当 dict 透传
    - responses 形态返回 (input_items=[], instructions="")
    仅在 system 插件整体被禁/加载失败时生效，主链路不至于抛错。
    """

    id = "__builtin_passthrough__"

    def serialize(self, messages: List[Dict[str, Any]], ctx: SerializeContext) -> SerializeResult:
        return SerializeResult(messages=list(messages), input_items=[], instructions="")

    def serialize_messages(self, messages: List[Dict[str, Any]], ctx: SerializeContext) -> List[Dict[str, Any]]:
        # 透传：只保留有 role 字段的项；其它异常形态让 LLM 端处理
        out: List[Dict[str, Any]] = []
        for m in messages or []:
            if isinstance(m, dict) and m.get("role"):
                out.append(m)
        return out

    def serialize_responses(self, messages: List[Dict[str, Any]], ctx: SerializeContext) -> tuple:
        # 兜底态不实现 responses 形态（openai 系统插件正常加载时本类不构造）
        return ([], "")
