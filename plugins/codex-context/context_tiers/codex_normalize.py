"""Codex 的请求副本规范化，映射到 DriFox 的并行 tool_calls 消息结构。"""

from __future__ import annotations

from app.plugins.contracts.context_policy import CACHE_PRESERVE, STAGE_SEND, STAGE_UI, TierOutcome
from app.plugins.sdk import resolve_model_capabilities


def _supports_audio(config: dict) -> bool:
    """未知能力时保留音频，避免丢弃尚未识别的多模态输入。"""
    value = config.get("supports_audio")
    if value is None:
        value = resolve_model_capabilities(config).get("supports_audio")
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() not in {"", "0", "false", "no", "off"}
    return bool(value)


def _compatible_media(msg: dict, images: bool, audio: bool) -> dict:
    content = msg.get("content")
    if not isinstance(content, list) or (images and audio):
        return msg
    result = []
    for part in content:
        kind = part.get("type") if isinstance(part, dict) else None
        if not images and kind in ("image", "input_image", "image_url", "image_ref"):
            part = {"type": "text", "text": "[当前模型不支持图像]"}
        elif not audio and kind in ("audio", "input_audio", "audio_url"):
            part = {"type": "text", "text": "[当前模型不支持音频]"}
        result.append(part)
    return msg if result == content else {**msg, "content": result}


def _pair_tools(messages: list[dict]) -> list[dict]:
    """同一次并行调用只接纳一份结果。缺失的补 aborted，游离结果不进入模型输入。"""
    result = []
    i = 0
    while i < len(messages):
        msg = messages[i]
        i += 1
        if msg.get("role") == "tool":
            continue
        if msg.get("role") != "assistant" or not msg.get("tool_calls"):
            result.append(msg)
            continue
        calls = {}
        for call in msg["tool_calls"]:
            if isinstance(call, dict) and (call_id := call.get("id")):
                calls.setdefault(call_id, call)
        if not calls:
            if msg.get("content"):
                result.append({k: v for k, v in msg.items() if k != "tool_calls"})
            continue
        results = {}
        hooks = []
        while i < len(messages):
            item = messages[i]
            if item.get("role") == "tool":
                results.setdefault(item.get("tool_call_id"), item)
            elif item.get("_hook_event") and not item.get("tool_calls"):
                hooks.append(item)
            else:
                break
            i += 1
        result.append(msg if len(calls) == len(msg["tool_calls"]) else {**msg, "tool_calls": list(calls.values())})
        for call_id, call in calls.items():
            result.append(
                results.get(call_id)
                or {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": (call.get("function") or {}).get("name", "tool"),
                    "content": "aborted",
                    "success": False,
                }
            )
        result.extend(hooks)
    return result


class CodexNormalizeTier:
    id = "codex_normalize"
    resolver_id = "codex"
    label = "Codex 历史规范化"
    description = "配对工具调用和结果，补齐中断的调用，过滤孤立结果，替换不支持的媒体"
    order = 32
    stages = frozenset({STAGE_SEND, STAGE_UI})
    cache_impact = CACHE_PRESERVE
    preview_safe = True
    per_message = True

    def should_apply(self, view) -> bool:
        return bool(view.messages)

    def apply(self, view) -> TierOutcome:
        result = _pair_tools(view.messages)
        if any(isinstance(m.get("content"), list) for m in result):
            cfg = view.llm_config
            images = cfg.get("supports_vision")
            if images is None or "声明_支持图像" in cfg:
                images = resolve_model_capabilities(cfg).get("supports_vision", True)
            audio = _supports_audio(cfg)
            result = [_compatible_media(m, images, audio) for m in result]
        if result == view.messages:
            return TierOutcome.skip()
        return TierOutcome(result, note="已校对工具调用或媒体类型")


def register(registry):
    registry.register(CodexNormalizeTier())
