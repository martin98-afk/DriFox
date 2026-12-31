# -*- coding: utf-8 -*-
"""OpenAI 默认序列化器。通过会话服务规范化消息，按协议组装 Chat 或 Responses 请求。"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from html import escape
from typing import Any

from drifox_zero.sdk import IMAGE_EXTENSIONS, SerializeContext, use, user_text
from drifox_zero.sdk import trace_enabled as _diag_trace_enabled
from loguru import logger

engine_messages = use("service.session_service:messages")


def _label_image_attachments(content: list, attachments: list[str]) -> list:
    """只在发送副本上为用户图片配对本地路径，保持原始正文与历史记录不变。"""
    extensions = IMAGE_EXTENSIONS | {".svg", ".ico"}
    paths = [p for p in attachments if os.path.splitext(p)[1].lower() in extensions]
    if not paths:
        return content

    # 桌面端先逐张编码图片，最后追加视频采样帧。失败、失效及超预算仍占一个槽位。
    slots = []
    has_video = len(paths) < len(attachments)
    for index, block in enumerate(content):
        if block.get("type") in ("image_ref", "image_url", "input_image", "image"):
            slots.append(index)
        elif block.get("type") == "text":
            text = block.get("text", "")
            if has_video and (text.startswith("[视频采样：") or len(slots) == len(paths)):
                break
            if text.startswith(("[该媒体附件解码失败", "[图片已省略：", "[图片已失效：")):
                slots.append(index)
    if len(slots) != len(paths):
        # 旧消息或第三方改写导致无法确定对应关系时，不猜测文件来源。
        return content

    result = []
    start = 0
    for number, (index, path) in enumerate(zip(slots, paths, strict=True), 1):
        block = content[index]
        if block["type"] == "text":
            continue
        result.extend(content[start:index])
        source = escape(os.path.abspath(path)).replace("\n", "&#10;").replace("\r", "&#13;")
        result.append({"type": "text", "text": f'<image name=[Image #{number}] path="{source}">'})
        result.append(block)
        result.append({"type": "text", "text": "</image>"})
        start = index + 1
    result.extend(content[start:])
    return result


def _legacy_tool_text(content: Any, *, responses: bool) -> str:
    """兼容返回多模态工具结果的旧服务，保留两种协议各自的占位规则。"""
    blocks = content if responses else engine_messages.extract_content_for_api(content)
    if isinstance(blocks, list):
        parts = []
        image_types = ("image_url", "input_image", "image") if responses else ("image_url",)
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                text = str(block.get("text", ""))
                if text or not responses:
                    parts.append(text)
            elif block.get("type") in image_types:
                parts.append("[Image: base64 data]")
        if parts or not responses:
            return "\n".join(parts)
    return engine_messages.extract_text_content(content) if responses else str(blocks or "")


def _project_messages(
    messages: list[dict[str, Any]], ctx: SerializeContext, *, responses: bool
) -> Iterator[tuple[dict[str, Any], str, Any]]:
    """单次请求内复用服务函数，下一次请求重新取用，避免跨热重载保留旧提供者。"""
    if not messages:
        return
    normalize = engine_messages.normalize_message
    prune = None
    for message in messages:
        normalized = normalize(message)
        if not normalized:
            continue
        role = normalized.get("role")
        content = normalized.get("content", "")
        if role == "tool":
            if not isinstance(content, str):
                content = _legacy_tool_text(content, responses=responses)
            # 入库时已由流水线定稿，仅对未标记的旧记录使用兼容裁剪。
            if not normalized.get("_context_ingested"):
                if prune is None:
                    prune = engine_messages.prune_tool_content_for_api
                content = prune(content)
            trace = normalized.get("ptc_trace")
            if (
                normalized.get("name") == "programmatic"
                and isinstance(trace, dict)
                and trace.get("partial_attempt") is True
            ):
                content += "\n[本次脚本有子调用失败或返回内容不完整，已生效的操作勿重复执行。]"
        elif role == "user" and ctx.supports_vision and isinstance(content, list):
            if attachments := normalized.get("_image_attachments"):
                content = _label_image_attachments(content, attachments)
        elif role != "user" and not isinstance(content, str):
            content = engine_messages.extract_text_content(content)
        yield normalized, role, content


class OpenAIChatSerializer:
    """根据适配器的协议标记选择请求格式。"""

    id = "openai"
    preserves_image_refs = True  # Chat 保留用户图片引用，发送时再由模型服务按预算恢复。

    def serialize(self, messages: list[dict[str, Any]], ctx: SerializeContext):
        from drifox_zero.sdk import SerializeResult

        if ctx.flags.use_responses_api:
            input_items, instructions = self.serialize_responses(messages, ctx)
            return SerializeResult(input_items=input_items, instructions=instructions)
        return SerializeResult(messages=self.serialize_messages(messages, ctx))

    def serialize_messages(self, messages: list[dict[str, Any]], ctx: SerializeContext) -> list[dict[str, Any]]:
        """组装 Chat 请求消息，保留图片、签名和推理字段。"""
        api_messages: list[dict[str, Any]] = []
        extract_content = build_call = None
        for normalized, role, content in _project_messages(messages, ctx, responses=False):
            if role == "user":
                if not isinstance(content, str):
                    if extract_content is None:
                        extract_content = engine_messages.extract_content_for_api
                    content = extract_content(content, supports_vision=ctx.supports_vision)
                if isinstance(content, str):
                    content = user_text(normalized, content)
                if not content:
                    continue
            elif role == "assistant":
                api_msg: dict[str, Any] = {"role": "assistant"}
                tool_calls = normalized.get("tool_calls")
                if content:
                    api_msg["content"] = content
                if tool_calls:
                    if build_call is None:
                        build_call = engine_messages.build_api_tool_call
                    api_msg["tool_calls"] = [build_call(tc, is_gemini=ctx.flags.is_gemini) for tc in tool_calls]
                reasoning = normalized.get("reasoning_content")
                if reasoning is not None:
                    api_msg["reasoning_content"] = reasoning
                elif ctx.flags.requires_reasoning_content and tool_calls:
                    api_msg["reasoning_content"] = ""
                if not content and not tool_calls:
                    api_msg["content"] = ""
                api_messages.append(api_msg)
                continue
            elif role == "tool":
                # 工具结果靠 ID 关联，部分兼容网关拒绝冗余的 name 字段。
                api_messages.append(
                    {"role": "tool", "tool_call_id": str(normalized.get("tool_call_id", "")), "content": content}
                )
                continue
            api_messages.append({"role": role, "content": content})
        return api_messages

    def serialize_responses(self, messages: list[dict[str, Any]], ctx: SerializeContext) -> tuple:
        """组装 Responses 输入，单独返回合并后的系统指令。"""
        _diag_t0 = time.perf_counter() if _diag_trace_enabled() else 0.0
        input_items: list[dict[str, Any]] = []
        instructions_parts: list[str] = []

        extract_content = None
        for normalized, role, content in _project_messages(messages, ctx, responses=True):
            if role == "system":
                if content:
                    instructions_parts.append(content)
                continue
            if role == "user":
                if isinstance(content, str):
                    content = user_text(normalized, content)
                if extract_content is None:
                    extract_content = engine_messages.extract_responses_content
                parts = extract_content(content, supports_vision=ctx.supports_vision)
                if parts:
                    input_items.append({"type": "message", "role": "user", "content": parts})
                continue
            if role == "assistant":
                if content:
                    input_items.append(
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": content}],
                        }
                    )
                replay = ctx.flags.replay_reasoning_text
                for tc in normalized.get("tool_calls") or ():
                    func = tc.get("function") or {}
                    call_id = tc.get("id") or tc.get("tool_call_id") or ""
                    name = func.get("name") or ""
                    if not call_id or not name:
                        continue
                    # DeepSeek 要求在首个有效调用前回放一次推理，缺失时用空格占位。
                    # 无可发送调用时不回放，避免孤立的 reasoning 项。
                    if replay:
                        reasoning = str(normalized.get("reasoning_content") or "").strip() or " "
                        input_items.append(
                            {
                                "type": "reasoning",
                                "summary": [],
                                "content": [{"type": "reasoning_text", "text": reasoning}],
                            }
                        )
                        replay = False
                    arguments = func.get("arguments") or "{}"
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
                input_items.append({"type": "function_call_output", "call_id": call_id, "output": content})

        instructions = "\n\n".join(instructions_parts)
        if _diag_t0:
            logger.debug(
                f"[responses-serialize] 耗时 {(time.perf_counter() - _diag_t0) * 1000:.2f}ms "
                f"msgs={len(messages)} items={len(input_items)}"
            )
        return input_items, instructions


def register(registry):
    """加载器负责附加来源。"""
    registry["model.serializer.register"](OpenAIChatSerializer())
