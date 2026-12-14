# -*- coding: utf-8 -*-
"""OpenAI 默认消息序列化器 — 系统插件实现（id="openai"）。

行为零变化原则：serialize_messages 与 message_content.messages_to_api 逐点等价
（含 to_api_message 的 system/user+multimodal/assistant+tool_calls+reasoning/tool
全部分支），serialize_responses 与 messages_to_responses_input 逐点等价。
辅助函数保持 import 复用 app.core.conversation.message_content（不搬动），仅组合逻辑落在此处。
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List

from loguru import logger

from app.core.conversation import message_content as mc
from app.plugins.contracts.message_serializer import SerializeContext
from app.utils._startup_probe import trace_enabled as _diag_trace_enabled


def _tool_text(message: Dict[str, Any], content: Any) -> str:
    """入库时已由流水线定稿，仅对未标记的旧记录使用兼容裁剪。"""
    text = str(content or "")
    return text if message.get("_context_ingested") else mc._prune_tool_content_for_api(text)


class OpenAIChatSerializer:
    """OpenAI chat/completions + Responses 形态序列化器（与旧函数逐点等价）"""

    id = "openai"

    def serialize(self, messages: List[Dict[str, Any]], ctx: SerializeContext):
        """单入口：按 ctx.flags.use_responses_api 路由到 chat/responses 形态。

        Phase C：worker 从「按协议形态调 3 个函数」收敛为 1 个入口 + 1 个结果对象。
        """
        from app.plugins.contracts.message_serializer import SerializeResult

        if ctx.flags.use_responses_api:
            input_items, instructions = self.serialize_responses(messages, ctx)
            return SerializeResult(input_items=input_items, instructions=instructions)
        return SerializeResult(messages=self.serialize_messages(messages, ctx))

    def serialize_messages(self, messages: List[Dict[str, Any]], ctx: SerializeContext) -> List[Dict[str, Any]]:
        """内部消息列表 → chat/completions API 消息列表（等价旧 messages_to_api）"""
        api_messages: List[Dict[str, Any]] = []
        for message in messages:
            api_message = self._to_api_message(message, ctx)
            if api_message:
                if api_message.get("role") == "user" and not api_message.get("content"):
                    continue
                api_messages.append(api_message)
        return api_messages

    def serialize_responses(self, messages: List[Dict[str, Any]], ctx: SerializeContext) -> tuple:
        """内部消息列表 → (input_items, instructions)（等价旧 messages_to_responses_input）"""
        # [E8-E] 全量序列化耗时打点：源码默认开，PROBE=0/打包版关（诊断守卫纪律）。
        # 为后续 [B1] 式增量投影决策供数——本路径每次发送全量逐条 normalize_message。
        _diag_t0 = time.perf_counter() if _diag_trace_enabled() else 0.0
        input_items: List[Dict[str, Any]] = []
        instructions_parts: List[str] = []

        for message in messages:
            normalized = mc.normalize_message(message)
            if not normalized:
                continue
            role = normalized.get("role")
            content = normalized.get("content", "")
            if role == "system":
                text = mc._extract_text_content(content)
                if text:
                    instructions_parts.append(text)
                continue
            if role == "user":
                parts = mc._extract_responses_content(content, supports_vision=ctx.supports_vision)
                if not parts:
                    continue
                input_items.append({"type": "message", "role": "user", "content": parts})
                continue
            if role == "assistant":
                tool_calls = normalized.get("tool_calls") or []
                text = mc._extract_text_content(content)
                if text:
                    input_items.append(
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": text}],
                        }
                    )
                # DeepSeek /responses thinking mode：工具轮次的 reasoning 必须以
                # reasoning_text item 回传，缺则 400 "reasoning_text ... must be
                # passed back"；空串同样被拒，缺字段时用空格占位（上游只校验
                # 存在性，实测占位可通过）。位置必须在 function_call 之前
                # （服务端要求 call 与 output 严格相邻，中间不许插条目）。
                if ctx.flags.replay_reasoning_text and tool_calls:
                    reasoning = normalized.get("reasoning_content")
                    input_items.append(
                        {
                            "type": "reasoning",
                            "summary": [],
                            "content": [
                                {"type": "reasoning_text", "text": str(reasoning or "").strip() or " "}
                            ],
                        }
                    )
                for tc in tool_calls:
                    func = tc.get("function") or {}
                    call_id = tc.get("id") or tc.get("tool_call_id") or ""
                    name = func.get("name") or ""
                    arguments = func.get("arguments") or "{}"
                    if not call_id or not name:
                        continue
                    input_items.append(
                        {
                            "type": "function_call",
                            "call_id": call_id,
                            "name": name,
                            "arguments": arguments
                            if isinstance(arguments, str)
                            else json.dumps(arguments, ensure_ascii=False),
                        }
                    )
                continue
            if role == "tool":
                call_id = str(normalized.get("tool_call_id", "") or "")
                if not call_id:
                    continue
                # tool 结果转为纯文本（Responses API 的 output 必须是字符串）
                output = mc._extract_text_content(content)
                if isinstance(content, list):
                    text_parts = []
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        if block.get("type") == "text":
                            text_parts.append(str(block.get("text", "")))
                        elif block.get("type") in ("image_url", "input_image", "image"):
                            text_parts.append("[Image: base64 data]")
                    output = "\n".join(p for p in text_parts if p) or output
                input_items.append(
                    {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": _tool_text(normalized, output),
                    }
                )
                continue

        instructions = "\n\n".join(p for p in instructions_parts if p)
        if _diag_t0:
            logger.debug(
                f"[responses-serialize] 耗时 {(time.perf_counter() - _diag_t0) * 1000:.2f}ms "
                f"msgs={len(messages)} items={len(input_items)}"
            )
        return input_items, instructions

    # ---------- chat/completions 单条转换（等价旧 to_api_message） ----------

    def _to_api_message(self, message: Dict[str, Any], ctx: SerializeContext) -> Dict[str, Any]:
        normalized_message = mc.normalize_message(message)
        if not normalized_message:
            return {}

        role = normalized_message.get("role")
        if role == "system":
            return {
                "role": "system",
                "content": mc._extract_text_content(normalized_message.get("content", "")),
            }
        if role == "user":
            raw_content = normalized_message.get("content", "")
            api_content = mc._extract_content_for_api(raw_content, supports_vision=ctx.supports_vision)
            api_msg = {
                "role": "user",
                "content": api_content,
            }
            # 如果 content 是 str 且有 params → 拼合上下文
            params = normalized_message.get("params", {})
            if params and isinstance(api_content, str):
                context_parts = [
                    str(value[1])
                    for value in params.values()
                    if isinstance(value, (list, tuple)) and len(value) > 1
                ]
                combined = "\n\n".join(part for part in context_parts if part)
                if combined:
                    api_msg["content"] = (
                        combined + "\n\n" + api_content
                        if api_content
                        else combined
                    )
            return api_msg
        if role == "assistant":
            api_msg: Dict[str, Any] = {
                "role": "assistant",
            }
            text = mc._extract_text_content(normalized_message.get("content", ""))
            if text:
                api_msg["content"] = text
            tool_calls = normalized_message.get("tool_calls")
            if tool_calls:
                api_msg["tool_calls"] = [
                    mc._build_api_tool_call(tc, is_gemini=ctx.flags.is_gemini) for tc in tool_calls
                ]
            # DeepSeek V4 thinking mode: 传递 reasoning_content
            reasoning = normalized_message.get("reasoning_content")
            if reasoning is not None:
                api_msg["reasoning_content"] = reasoning
            if ctx.flags.requires_reasoning_content and tool_calls and "reasoning_content" not in api_msg:
                api_msg["reasoning_content"] = ""
            # 确保 content 或 tool_calls 存在，避免 API 报 "content or tool_calls must be set"
            if "content" not in api_msg and "tool_calls" not in api_msg:
                api_msg["content"] = ""
            return api_msg
        if role == "tool":
            raw_content = normalized_message.get("content", "")
            # tool 结果支持 multimodal（如图片 base64 描述）
            tool_content = mc._extract_content_for_api(raw_content)
            # tool 消息的 content 必须是字符串（OpenAI 协议要求）
            # 如果有 image_url 块，将其转换为文本描述
            if isinstance(tool_content, list):
                tool_text_parts = []
                for block in tool_content:
                    if isinstance(block, dict):
                        if block.get("type") == "text":
                            tool_text_parts.append(str(block.get("text", "")))
                        elif block.get("type") == "image_url":
                            # tool 结果中的图片转为文本描述
                            tool_text_parts.append("[Image: base64 data]")
                tool_content = "\n".join(tool_text_parts)
            # 不输出 name：OpenAI 协议中 tool 消息的 name 是可选冗余字段
            # （关联靠 tool_call_id）；上游为 anthropic-messages 兼容端点/转换
            # 网关时，messages[i].name 会触发 400 "cannot preserve named
            # conversation participants"（2026-11-07 实测）。
            return {
                "role": "tool",
                "tool_call_id": str(normalized_message.get("tool_call_id", "")),
                "content": _tool_text(normalized_message, tool_content),
            }
        return {
            "role": role,
            "content": mc._extract_text_content(normalized_message.get("content", "")),
        }


def register(registry):
    """系统插件注册入口 — 被 runtime_component_loader.scan_roots 调用。

    source 由 loader 的 _RegistryProxy 强制为 "plugin:system"，
    本函数不显式传入，保持与 tools/providers 插件约定一致。
    """
    registry.register(OpenAIChatSerializer())
