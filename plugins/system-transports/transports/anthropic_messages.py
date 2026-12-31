# -*- coding: utf-8 -*-
"""Anthropic Messages 协议传输器（id="anthropic_messages"）。

适用面：任何只提供 `/v1/messages`（Anthropic 原生协议）的端点——官方
api.anthropic.com 与按模型硬分流的中转站（典型 OAIPro：gpt 系只认
chat/completions，claude 系只认 /v1/messages，打错端点报 403）。

分层（对齐 plugins.session_backend.contracts.protocol_transport）：
- 请求组装：OpenAI 形态 api_messages → Anthropic Messages 形态（含角色合并、
  tool_calls ↔ tool_use、tool role ↔ tool_result、多模态 image_url → image）
- 请求发出：httpx POST + SSE 行读
- 响应归一：SSE 事件 → StreamEvent（协议形状 → 归一化事件）
- 错误映射：Anthropic 错误串 → worker 自愈 kind（当前无匹配项，恒 None）

无状态纪律：注册表实例全进程共享，本类不持有任何 per-request 状态
（连接池由 worker 按任务持有，独立调用时随流释放）。

Auth：worker 传入的 auth_headers 只管 bce 与服务商伪装头，Bearer 不在其中
（OpenAI 路径由 SDK 自己加）。因此本 transport 自己组装双头：
`x-api-key`（官方要求）+ `Authorization: Bearer`（中转站惯用）+ `anthropic-version`。
"""

from __future__ import annotations

import json
import logging
import re
import socket
import time
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urlsplit

import httpx
from drifox_zero.sdk import (
    ResponseTimeout,
    StreamEvent,
    StreamInterruptedError,
    TransportHTTPError,
    UploadTimeout,
    cache_read_tokens,
    current_request,
    normalize_reasoning_effort,
    resolve_model_capabilities,
    use,
)

try:
    from drifox_zero.sdk import build_model_http_client
except ImportError:
    # 热更新时静态导出表可能尚未刷新，仍需经过能力池授权。

    build_model_http_client = use("service.foundation:model_http").build_model_http_client

logger = logging.getLogger(__name__)

ANTHROPIC_VERSION = "2023-06-01"

# 提示缓存断点（Anthropic 前缀缓存是 opt-in：不发 cache_control，服务端既不写
# 也不读，命中率恒 0；新版 automatic caching 仍需顶层一个 cache_control 字段）。
# 官方最多 4 个断点，分别留给工具、系统指令、稳定历史和当前输入。
CACHE_CONTROL_MARKER: Dict[str, str] = {"type": "ephemeral"}

# llm_config["提示缓存"] 显式为假时关闭；未声明默认开启（不支持断点的中转会被
# 400 自动降级，见 create_stream）
_CACHE_OFF_VALUES = (False, 0, "0", "false", "False", "off", "关闭")

def _prompt_cache_enabled(cfg: Dict[str, Any]) -> bool:
    """「提示缓存」配置项解析：缺省开启，显式假值关闭。"""
    value = (cfg or {}).get("提示缓存")
    if value is None or value == "":
        return True
    return value not in _CACHE_OFF_VALUES

# 默认输出上限（Anthropic 协议 max_tokens 必填）
DEFAULT_MAX_TOKENS = 8192

# 思考默认预算（开启思考但用户未给「思考预算」时）
DEFAULT_THINKING_BUDGET = 4096

# Anthropic 思考协议分代（官方 thinking-troubleshooting 文档，2026-11 核对）：
# - Claude 4.5 及以下：仅 enabled+budget_tokens，发 adaptive 反而 400
# - Claude 4.6：两种都收（enabled 已弃用，优先 adaptive）
# - Claude 4.7+ / 5.x：仅 adaptive，发 enabled 直接 400；强度走 output_config.effort
# 版本从模型名解析（兼容中转站别名/日期后缀/点号分隔）；caps 显式声明
# thinking_enable_value 时优先（对齐 openai_chat 的声明优先链）。
_CLAUDE_VERSION_RE = re.compile(
    r"claude-(?:opus|sonnet|haiku|fable|mythos)-(\d{1,2})(?:[.-](\d{1,2})(?!\d))?",
    re.IGNORECASE,
)
# 旧命名：claude-3-5-sonnet（版本号在 family 前）
_CLAUDE_LEGACY_VERSION_RE = re.compile(
    r"claude-(\d{1,2})-(\d{1,2})-(?:opus|sonnet|haiku)", re.IGNORECASE
)
# adaptive 模式 effort 协议全集（caps 无档位数据时的归一化基准；
# 并非每个模型都支持 xhigh/max，有 models.dev 档位时以其为准）
_ANTHROPIC_EFFORT_VALUES = ["low", "medium", "high", "xhigh", "max"]


def _claude_thinking_type(model: str) -> str:
    """按模型名推断 thinking.type：4.6+ → adaptive，其余/解析失败 → enabled。

    minor 限 1~2 位数字且后不接数字：claude-opus-4-20250514 的日期后缀
    不得被当成 minor=20（4.0 仍走 enabled）。无 minor 的 claude-opus-5
    按 major≥5 判 adaptive。
    """
    m = _CLAUDE_VERSION_RE.search(model) or _CLAUDE_LEGACY_VERSION_RE.search(model)
    if not m:
        return "enabled"
    major = int(m.group(1))
    minor = int(m.group(2)) if m.group(2) else 0
    if major > 4 or (major == 4 and minor >= 6):
        return "adaptive"
    return "enabled"

# 采样参数弃用分代（官方文档 2026-11 核对）：Opus 4.7 起 temperature /
# top_p / top_k 弃用，任何非默认值即 400；4.6 及以下不受影响。注意与
# thinking 分代（4.6 起 adaptive）边界不同，勿复用同一判断。
_SAMPLING_DEPRECATED_MIN = (4, 7)

def _claude_rejects_sampling_params(model: str) -> bool:
    """该 Claude 是否拒绝 temperature/top_p/top_k（4.7+ 非默认值即 400）。"""
    m = _CLAUDE_VERSION_RE.search(model) or _CLAUDE_LEGACY_VERSION_RE.search(model)
    if not m:
        return False
    major = int(m.group(1))
    minor = int(m.group(2)) if m.group(2) else 0
    return (major, minor) >= _SAMPLING_DEPRECATED_MIN

# 配置键 → Anthropic 请求顶层键（只映射本协议认的参数）
_PASSTHROUGH_TOP_LEVEL = {
    "温度": "temperature",
    "top_p": "top_p",
    "top_k": "top_k",
}

# 非 API 参数（配置元数据），不得进请求体
_CONFIG_ONLY_KEYS = frozenset(
    {
        "API_KEY",
        "API_URL",
        "API_BASE",
        "认证方式",
        "模型名称",
        "系统提示",
        "启用技能",
        "协议入口",
        "name",
        "provider_name",
        "config_id",
        "display_name",
        "_suffix_index",
        "备注",
        "获取地址",
        "模型列表",
        "capability_type",
        "最大Token",
        "最大输出",
        "最大新Token",
        "思考模式",
        "思考等级",
        "思考预算",
        "cookie",
    }
)


def _messages_endpoint(api_url: str) -> str:
    """API_URL → /v1/messages 完整地址（容忍已带或不带 /v1）。

    空 API_URL 直接抛错：transport 是通用组件，不得对任何站点域名做兜底——
    静默替用户选目标 = 把他的 API Key 发给第三方。
    """
    base = str(api_url or "").strip().rstrip("/")
    if not base:
        raise RuntimeError("Anthropic 通道缺少 API_URL 配置")
    if base.endswith("/v1"):
        return base + "/messages"
    return base + "/v1/messages"


def _split_data_uri(url: str) -> Optional[Dict[str, str]]:
    """data:image/png;base64,xxxx → Anthropic image source；非 data URI 返回 None。"""
    if not isinstance(url, str) or not url.startswith("data:"):
        return None
    comma = url.find(",")
    if comma == -1:
        return None
    meta = url[5:comma]
    payload = url[comma + 1 :]
    media_type = meta.split(";")[0] or "image/png"
    if "base64" not in meta:
        return None
    return {"type": "base64", "media_type": media_type, "data": payload}


def _content_blocks(content: Any, supports_vision: bool = True) -> List[Dict[str, Any]]:
    """OpenAI 形态 content → Anthropic content block 数组。"""
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    blocks: List[Dict[str, Any]] = []
    if not isinstance(content, list):
        return blocks
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            text = str(block.get("text", "") or "")
            if text:
                blocks.append({"type": "text", "text": text})
        elif btype in ("image_url", "input_image"):
            if not supports_vision:
                blocks.append({"type": "text", "text": "[Image: 已省略]"})
                continue
            holder = block.get("image_url") or block.get("image") or {}
            url = holder.get("url") if isinstance(holder, dict) else holder
            source = _split_data_uri(str(url or ""))
            if source:
                blocks.append({"type": "image", "source": source})
            elif url:
                blocks.append({"type": "image", "source": {"type": "url", "url": str(url)}})
        elif btype == "image":
            source = block.get("source")
            if isinstance(source, dict) and source.get("data"):
                blocks.append({"type": "image", "source": source})
        else:
            # 未知块降级为文本，避免静默丢内容
            text = str(block.get("text", "") or "")
            if text:
                blocks.append({"type": "text", "text": text})
    return blocks


def _tool_result_text(content: Any) -> str:
    """tool 消息 content → Anthropic tool_result 的 content 字符串。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                parts.append(str(block.get("text", "") or ""))
            elif block.get("type") in ("image_url", "input_image"):
                parts.append("[Image: base64 data]")
        return "\n".join(p for p in parts if p)
    return str(content or "")


def _parse_tool_input(arguments: Any) -> Dict[str, Any]:
    """tool_call.arguments（JSON 字符串或 dict）→ Anthropic tool_use.input。"""
    if isinstance(arguments, dict):
        return arguments
    text = str(arguments or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def build_anthropic_messages(
    api_messages: List[Dict[str, Any]],
    supports_vision: bool = True,
) -> tuple:
    """OpenAI 形态消息列表 → (system_prompt, anthropic_messages)。

    Anthropic 协议约束（实测 oaipro 一致）：
    - system 只能顶层给一次，多条合并为单个字符串
    - user / assistant 必须交替，连续同角色要合并 content 数组
    - 工具结果走 user 侧的 tool_result block，不是独立 role
    """
    system_parts: List[str] = []
    merged: List[Dict[str, Any]] = []

    def _push(role: str, blocks: List[Dict[str, Any]]) -> None:
        if not blocks:
            return
        if merged and merged[-1].get("role") == role:
            merged[-1]["content"].extend(blocks)
        else:
            merged.append({"role": role, "content": list(blocks)})

    for msg in api_messages or []:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role", "") or "")
        if role == "system":
            text = msg.get("content")
            if isinstance(text, str) and text:
                system_parts.append(text)
            elif isinstance(text, list):
                joined = "\n".join(
                    str(b.get("text", "") or "")
                    for b in text
                    if isinstance(b, dict) and b.get("type") == "text"
                )
                if joined:
                    system_parts.append(joined)
            continue
        if role == "user":
            _push("user", _content_blocks(msg.get("content", ""), supports_vision))
            continue
        if role == "assistant":
            blocks: List[Dict[str, Any]] = []
            text_blocks = _content_blocks(msg.get("content", ""), supports_vision)
            blocks.extend(text_blocks)
            for tc in msg.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                func = tc.get("function") or {}
                name = str(func.get("name", "") or "")
                if not name:
                    continue
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": str(tc.get("id", "") or ""),
                        "name": name,
                        "input": _parse_tool_input(func.get("arguments")),
                    }
                )
            _push("assistant", blocks)
            continue
        if role == "tool":
            call_id = str(msg.get("tool_call_id", "") or "")
            if not call_id:
                continue
            _push(
                "user",
                [
                    {
                        "type": "tool_result",
                        "tool_use_id": call_id,
                        "content": _tool_result_text(msg.get("content", "")),
                    }
                ],
            )
            continue

    return ("\n\n".join(p for p in system_parts if p), merged)


def build_anthropic_tools(
    tools: Optional[List[Dict[str, Any]]],
    cache_control: bool = False,
) -> List[Dict[str, Any]]:
    """OpenAI function 工具列表 → Anthropic tools 形态。

    cache_control=True 时在最后一个工具上挂缓存断点：Anthropic 按
    tools → system → messages 顺序渲染并做前缀匹配，末项断点覆盖整段工具定义。
    system 频繁变动（记忆/项目笔记注入）时，这一段仍能命中。
    """
    out: List[Dict[str, Any]] = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        func = tool.get("function") if isinstance(tool.get("function"), dict) else tool
        name = str(func.get("name", "") or "")
        if not name:
            continue
        item: Dict[str, Any] = {"name": name}
        desc = func.get("description")
        if desc:
            item["description"] = str(desc)
        schema = func.get("parameters")
        item["input_schema"] = schema if isinstance(schema, dict) else {"type": "object", "properties": {}}
        out.append(item)
    if cache_control and out:
        out[-1]["cache_control"] = dict(CACHE_CONTROL_MARKER)
    return out


def mark_last_message_cacheable(messages: List[Dict[str, Any]]) -> bool:
    """在最后一条消息的最后一个非空 content block 上挂缓存断点（原地）。

    空块（空 text）会被服务端拒绝，跳过继续往前找。返回是否挂上。
    """
    for msg in reversed(messages or []):
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for block in reversed(content):
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if not btype:
                continue
            if btype == "text" and not str(block.get("text", "") or ""):
                continue
            block["cache_control"] = dict(CACHE_CONTROL_MARKER)
            return True
    return False


def _mark_history_cacheable(merged: list[dict]) -> bool:
    """保留上一轮 user（含工具结果）的末块断点。"""
    # 一次追加 ≥20 个位置时，仅靠末块回看已够不到上次写入的断点。
    for message in reversed(merged):
        if message["role"] == "user" and "cache_control" not in message["content"][-1]:
            return mark_last_message_cacheable([message])
    return False


def strip_cache_markers(body: Dict[str, Any]) -> int:
    """剥除请求体里所有 cache_control（原地），返回剥除个数。

    仅用于端点拒绝该字段时的降级重发。
    """
    removed = 0
    system = body.get("system")
    if isinstance(system, list):
        for block in system:
            if isinstance(block, dict) and block.pop("cache_control", None) is not None:
                removed += 1
    for tool in body.get("tools") or []:
        if isinstance(tool, dict) and tool.pop("cache_control", None) is not None:
            removed += 1
    for msg in body.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        for block in msg.get("content") or []:
            if isinstance(block, dict) and block.pop("cache_control", None) is not None:
                removed += 1
    return removed

def _map_stop_reason(stop_reason: Optional[str]) -> str:
    """Anthropic stop_reason → OpenAI finish_reason（sink 按 OpenAI 语义判截断）。"""
    mapping = {
        "end_turn": "stop",
        "stop_sequence": "stop",
        "tool_use": "tool_calls",
        "max_tokens": "length",
        "refusal": "content_filter",
    }
    return mapping.get(str(stop_reason or ""), "stop")


class AnthropicMessagesStream:
    """可迭代 + 可 close() 的 SSE 流。

    - 迭代产出 StreamEvent
    - close() 释放底层连接（worker 的 _finish_stream_response 会调）
    - get_extra_info("socket")：供 worker 取消时定位 socket 做半关闭（不释放对象）
    """

    def __init__(self, resp: httpx.Response, client: httpx.Client | None, supports_thinking: bool = True) -> None:
        self._client = client
        self._resp = resp
        self._supports_thinking = supports_thinking
        self._closed = False
        self._events = self._iter_events()

    # ── worker 取消支持 ──
    def get_extra_info(self, name: str, default: Any = None) -> Any:
        if name != "socket":
            return default
        try:
            stream = self._resp.extensions.get("network_stream")
            sock = stream.get_extra_info("socket") if stream else None
            return sock if isinstance(sock, socket.socket) else default
        except Exception:
            return default

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._resp.close()
        finally:
            if self._client is not None:
                self._client.close()

    def __iter__(self) -> Iterator[StreamEvent]:
        return self._events

    # ── 事件解析 ──
    def _iter_events(self) -> Iterator[StreamEvent]:
        try:
            yield from self._parse_sse()
        finally:
            self.close()

    def _records(self, lines: Iterator[str]) -> Iterator[dict | None]:
        """按 SSE 空行组合分行 JSON，兼容未插空行的单行事件。坏包不能静默跳过。"""
        pending = []
        for line in lines:
            if self._closed:
                return
            if line.startswith("data:"):
                payload = line[5:].removeprefix(" ")
                if not pending:
                    if not payload.strip():
                        continue
                    if payload.strip() == "[DONE]":
                        yield None
                        return
                    try:
                        data = json.loads(payload)
                    except json.JSONDecodeError:
                        pending.append(payload)
                        continue
                    if not isinstance(data, dict):
                        raise StreamInterruptedError("Anthropic 流式事件格式异常，回复可能不完整。")
                    yield data
                else:
                    pending.append(payload)
            elif not line and pending:
                try:
                    data = json.loads("\n".join(pending))
                except json.JSONDecodeError as exc:
                    raise StreamInterruptedError("Anthropic 流式事件损坏，回复可能不完整。") from exc
                pending.clear()
                if not isinstance(data, dict):
                    raise StreamInterruptedError("Anthropic 流式事件格式异常，回复可能不完整。")
                yield data
        if pending and not self._closed:
            raise StreamInterruptedError("Anthropic 流式事件不完整，连接已结束。")

    def _parse_sse(self) -> Iterator[StreamEvent]:
        raw_usage: Dict[str, Any] = {}
        stop_reason: Optional[str] = None
        saw_output = False
        completed = False
        # block index → tool_use id 映射：input_json_delta 只带 index，不带 id
        index_to_tool_id: Dict[int, str] = {}

        initial_inputs: dict[str, dict] = {}
        lines = iter(self._resp.iter_lines())
        for data in self._records(lines):
            if self._closed:
                return
            if data is None:  # 兼容网关的 [DONE]
                completed = True
                break
            etype = str(data.get("type", "") or "")

            if etype == "message_start":
                usage = ((data.get("message") or {}).get("usage")) or {}
                if isinstance(usage, dict):
                    raw_usage.update(usage)
                continue

            if etype == "content_block_start":
                block = data.get("content_block") or {}
                index = _int_or(data.get("index"), -1)
                if block.get("type") == "tool_use":
                    saw_output = True
                    tool_id = str(block.get("id", "") or "")
                    if index >= 0 and tool_id:
                        index_to_tool_id[index] = tool_id
                        if isinstance(block.get("input"), dict) and block["input"]:
                            initial_inputs[tool_id] = block["input"]
                    yield StreamEvent(
                        type="tool_call_begin",
                        tool_call_id=tool_id,
                        name=str(block.get("name", "") or ""),
                        index=index,
                    )
                elif block.get("type") == "text" and str(block.get("text", "") or ""):
                    # 少数实现直接在 start 里给首段文本
                    saw_output = True
                    yield StreamEvent(type="content_delta", text=str(block.get("text", "")))
                continue

            if etype == "content_block_delta":
                delta = data.get("delta") or {}
                dtype = str(delta.get("type", "") or "")
                index = _int_or(data.get("index"), -1)
                if dtype == "text_delta":
                    text = str(delta.get("text", "") or "")
                    if text:
                        saw_output = True
                        yield StreamEvent(type="content_delta", text=text)
                elif dtype == "thinking_delta":
                    text = str(delta.get("thinking", "") or "")
                    if text and self._supports_thinking:
                        saw_output = True
                        yield StreamEvent(type="reasoning_delta", text=text)
                elif dtype == "input_json_delta":
                    partial = str(delta.get("partial_json", "") or "")
                    if partial:
                        saw_output = True
                        tool_id = index_to_tool_id.get(index, "")
                        initial_inputs.pop(tool_id, None)
                        yield StreamEvent(
                            type="tool_args_delta",
                            tool_call_id=tool_id,
                            text=partial,
                            index=index,
                        )
                continue

            if etype == "message_delta":
                delta = data.get("delta") or {}
                if delta.get("stop_reason"):
                    stop_reason = str(delta.get("stop_reason"))
                usage = data.get("usage") or {}
                if isinstance(usage, dict):
                    # 增量可只给输出量，空值不能抹掉首包的输入和缓存计数。显式 0 仍有效。
                    raw_usage.update((key, value) for key, value in usage.items() if value is not None)
                continue

            if etype == "error":
                err = data.get("error") or {}
                raise StreamInterruptedError(
                    f"[服务端流式错误] {err.get('message') or err.get('type') or '模型响应失败'}",
                    retryable=not saw_output and err.get("type") in ("overloaded_error", "rate_limit_error", "api_error"),
                )

            if etype == "message_stop":
                completed = True
                break

        if self._closed:
            return
        if not completed:
            raise StreamInterruptedError("[连接中断] Anthropic 响应缺少结束标记，已收到的内容可能不完整。")
        # 某些兼容服务只在块开始事件中给出完整输入。收到分片的调用已从此表移除。
        for tool_id, arguments in initial_inputs.items():
            yield StreamEvent(
                type="tool_call_done",
                tool_call_id=tool_id,
                arguments=json.dumps(arguments, ensure_ascii=False, separators=(",", ":")),
            )
        # 提前 break 会让 httpcore 丢弃尚未读到 EndOfMessage 的 TCP 连接。
        # 仅在宿主连接池能限制尾段等待时尝试复用，独立请求仍按原行为关闭。
        if self._client is None:
            network = self._resp.extensions.get("network_stream")
            drain = getattr(network, "drain_response_tail", None)
            if callable(drain):
                drain(lines)
        if raw_usage:
            # message_delta 常只给累计输出。先合并原始字段，以免把首包输入和缓存量重置成零。
            pending_usage = _usage_from_anthropic(raw_usage)
            # 打点用于验证渠道是否透传断点：read/write 全 0 且 breaks>0 说明
            # 中转把 cache_control 吞了（或前缀不足最小可缓存长度）
            details = pending_usage.get("prompt_tokens_details") or {}
            logger.debug(
                f"[AnthropicCache] usage prompt={pending_usage.get('prompt_tokens', 0)} "
                f"read={details.get('cached_tokens', 'unknown')} "
                f"write={pending_usage.get('cache_creation_tokens', 0)} "
                f"out={pending_usage.get('completion_tokens', 0)}"
            )
            yield StreamEvent(type="usage", usage=dict(pending_usage))
        if saw_output or stop_reason:
            yield StreamEvent(type="finish", finish_reason=_map_stop_reason(stop_reason))


def _int_or(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _usage_from_anthropic(usage: Dict[str, Any], output_key: str = "output_tokens") -> Dict[str, Any]:
    """Anthropic usage → OpenAI 语义 usage（sink 与 cache_tracker 都按 OpenAI 形态读）。

    换算依据（实测 oaipro 回包）：Anthropic 的 input_tokens 不含缓存命中
    （cache_read_input_tokens 与之并列），而 OpenAI 的 prompt_tokens 含缓存。
    故 prompt_tokens = input + cache_read + cache_creation；命中量放
    prompt_tokens_details.cached_tokens，cache_tracker 据此算命中率，
    上下文占用也才能拿到真实总输入量。
    """
    if not isinstance(usage, dict):
        return {}
    base_input = _int_or(usage.get("input_tokens"), 0)
    cache_read = cache_read_tokens(usage)
    cache_creation = _int_or(usage.get("cache_creation_input_tokens"), 0)
    cc = usage.get("cache_creation")
    if isinstance(cc, dict):
        cache_creation = max(cache_creation, sum(_int_or(v, 0) for v in cc.values()))
    output = _int_or(usage.get(output_key), 0)
    prompt = base_input + (cache_read or 0) + cache_creation
    return {
        "prompt_tokens": prompt,
        "completion_tokens": output,
        "total_tokens": prompt + output,
        **({"cost_usd": usage["cost_usd"]} if usage.get("cost_usd") is not None else {}),
        **({"prompt_tokens_details": {"cached_tokens": cache_read}} if cache_read is not None else {}),
        # prompt 已包含这部分输入，保留写入分档供 tracker 展示和计费估算。
        "cache_creation_tokens": cache_creation,
        **({"cache_creation": cc} if isinstance(cc, dict) else {}),
    }


def _post_messages(client: httpx.Client, url: str, headers: Dict[str, str], body: Dict[str, Any], request_observer):
    """缓存兼容重发和网络重试共用调用方的发送额度。独立调用时只补发一次写超时。"""
    control = current_request()
    retried = False
    if control and "cache_control" in control.unsupported:
        strip_cache_markers(body)
    while True:
        if control:
            control.claim()
        if request_observer is not None:
            request_observer(body)
        payload = json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        write_limit = 60.0 if retried or (control and control.sent > 1) else 30.0
        timeout = httpx.Timeout(180.0, connect=30.0, write=write_limit)
        request = client.build_request("POST", url, headers=headers, content=payload, timeout=timeout)
        try:
            resp = client.send(request, stream=True)
        except httpx.WriteTimeout as exc:
            if not control and not retried:
                retried = True
                time.sleep(1.0)
                continue
            raise UploadTimeout(
                f"Anthropic 通道上传超时（请求体 {len(payload) / 1024:.1f} KiB）。请检查网络或代理连接。"
            ) from exc
        except httpx.ReadTimeout as exc:
            raise ResponseTimeout("Anthropic 等待响应头超时，服务端可能已收到请求，未自动重发。") from exc

        if resp.status_code == 200:
            return resp
        try:
            resp.read()
            detail = resp.text[:500]
        except httpx.TransportError:
            # 失败响应本身也可能断流，保留已经拿到的 401/429 等状态和 Retry-After。
            detail = "未能完整读取错误详情"
        finally:
            resp.close()
        if (
            resp.status_code == 400
            and "cache_control" in detail
            and (not control or control.sent < control.limit)
            and strip_cache_markers(body)
        ):
            if control:
                control.unsupported.add("cache_control")
            logger.warning("[AnthropicCache] 端点拒绝 cache_control，去掉缓存断点重试")
            continue
        raise TransportHTTPError(f"Anthropic 通道 HTTP {resp.status_code}: {detail}", resp)


class AnthropicMessagesTransport:
    """Anthropic Messages 协议传输器（无状态，进程级共享实例）。"""

    id = "anthropic_messages"
    supports_input_capture = True
    native_http_client = True
    supports_streaming = True

    # ---------- 组装 ----------

    def build_request(self, llm_config: Dict[str, Any], cap_max_tokens: Any = None) -> Dict[str, Any]:
        """llm_config → Anthropic 请求体（不含 messages/system/tools）。"""
        cfg = llm_config or {}
        model = str(cfg.get("模型名称", "") or "").strip()
        requested = _int_or(cfg.get("最大输出") or cfg.get("最大Token") or 0, 0)
        if callable(cap_max_tokens) and model:
            try:
                requested = _int_or(cap_max_tokens(model, requested), requested)
            except Exception:
                pass
        max_tokens = requested if requested > 0 else DEFAULT_MAX_TOKENS

        body: Dict[str, Any] = {"model": model, "max_tokens": max_tokens}

        if not _claude_rejects_sampling_params(model):
            for cn_key, en_key in _PASSTHROUGH_TOP_LEVEL.items():
                value = cfg.get(cn_key)
                if value is None or value == "":
                    continue
                body[en_key] = value
        # 4.7+：temperature/top_p/top_k 弃用（非默认值即 400），整组不透传

        # 思考：按模型分代选协议形状（见 _claude_thinking_type）
        if cfg.get("思考模式") is True:
            caps = resolve_model_capabilities(cfg)
            enable_value = caps.get("thinking_enable_value") or _claude_thinking_type(model)
            if enable_value == "adaptive":
                # adaptive 无预算概念：不发送 budget_tokens，也不抬 max_tokens；
                # 强度由 output_config.effort 软引导（未设等级则用服务端默认）
                body["thinking"] = {"type": "adaptive"}
                effort = cfg.get("思考等级")
                if effort not in (None, ""):
                    body["output_config"] = {
                        "effort": normalize_reasoning_effort(
                            effort,
                            caps.get("reasoning_effort_values") or _ANTHROPIC_EFFORT_VALUES,
                        )
                    }
            else:
                # enabled（4.5 及以下）：max_tokens 必须大于预算
                budget = _int_or(cfg.get("思考预算") or DEFAULT_THINKING_BUDGET, DEFAULT_THINKING_BUDGET)
                budget = max(1024, budget)
                if max_tokens <= budget:
                    max_tokens = budget + 1024
                    body["max_tokens"] = max_tokens
                body["thinking"] = {"type": "enabled", "budget_tokens": budget}
            # 开启 thinking 时 Anthropic 只接受 temperature=1
            body.pop("temperature", None)
        return body

    # ---------- 请求发出 ----------

    def create_stream(
        self,
        llm_config: Dict[str, Any],
        messages: List[Dict[str, Any]],
        tools: Optional[List[Dict[str, Any]]] = None,
        auth_headers: Optional[Dict[str, str]] = None,
        api_messages: Optional[List[Dict[str, Any]]] = None,
        client: Any = None,
        cap_max_tokens: Any = None,
        request_observer=None,
    ) -> Any:
        """发请求并返回产出 StreamEvent 的流（惰性迭代，调用即发请求）。

        worker 借出任务独占的 httpx 连接池。旧宿主传 OpenAI 客户端或独立调用时自行建连。
        """
        cfg = llm_config or {}
        model = str(cfg.get("模型名称", "") or "").strip()
        if not model:
            raise RuntimeError("Anthropic 通道缺少「模型名称」配置")
        # 端点校验前置：配置缺失要报「缺什么」，而不是被消息转换的错误掩盖
        url = _messages_endpoint(str(cfg.get("API_URL", "") or ""))

        source = api_messages if api_messages is not None else messages
        supports_vision = bool(cfg.get("supports_vision", True))
        system_prompt, anth_messages = build_anthropic_messages(source, supports_vision)
        if not anth_messages:
            raise RuntimeError("Anthropic 通道没有可发送的消息")

        cache_on = _prompt_cache_enabled(cfg)
        anth_tools = build_anthropic_tools(tools, cache_control=cache_on)
        body = self.build_request(cfg, cap_max_tokens=cap_max_tokens)
        body["messages"] = anth_messages
        if system_prompt:
            body["system"] = system_prompt
        if anth_tools:
            body["tools"] = anth_tools
        body["stream"] = True

        # API Key 和订阅共用官方端点。兼容端点沿用原策略，有工具时保持 system 字符串形态。
        breakpoints = 0
        if cache_on:
            official = urlsplit(url).hostname == "api.anthropic.com"
            breakpoints = 1 if anth_tools else 0
            if mark_last_message_cacheable(anth_messages):
                breakpoints += 1
            if system_prompt and (official or not anth_tools):
                body["system"] = [{"type": "text", "text": system_prompt, "cache_control": dict(CACHE_CONTROL_MARKER)}]
                breakpoints += 1
            if official and _mark_history_cacheable(anth_messages):
                breakpoints += 1
        logger.debug(
            f"[AnthropicCache] model={model} enabled={cache_on} breaks={breakpoints} "
            f"tools={len(anth_tools)} msgs={len(anth_messages)} system_chars={len(system_prompt)}"
        )

        headers = {
            "content-type": "application/json",
            "accept": "text/event-stream",
            "anthropic-version": ANTHROPIC_VERSION,
        }
        api_key = str(cfg.get("API_KEY", "") or "").strip()
        if api_key:
            # 双头兼容：Anthropic 官方只认 x-api-key，多数中转站（含 oaipro 实测）
            # 认 Bearer；两个都带，服务端各取所需，互不干扰
            headers["x-api-key"] = api_key
            headers["authorization"] = f"Bearer {api_key}"
        if auth_headers:
            # worker 算好的伪装头（extra_headers）优先，但不得覆盖协议必需头
            for key, value in auth_headers.items():
                if str(key).lower() in ("content-type", "accept", "anthropic-version"):
                    continue
                headers[str(key).lower()] = value

        control = current_request()
        if turn := getattr(control, "transport_session", None):
            body["messages"] = turn.prepare_images(body["messages"], control)
            if turn.files and turn.files.used:
                beta = "files-api-2025-04-14"
                headers["anthropic-beta"] = ",".join(filter(None, (headers.get("anthropic-beta"), beta)))
        owned = None if isinstance(client, httpx.Client) else build_model_http_client()
        try:
            resp = _post_messages(owned if owned is not None else client, url, headers, body, request_observer)
            return AnthropicMessagesStream(resp, owned, supports_thinking=cfg.get("思考模式") is True)
        except BaseException:
            if owned is not None:
                owned.close()
            raise

    # ---------- 错误映射 ----------

    def classify_error(self, error_str: str) -> Optional[str]:
        """当前无 Anthropic 专属自愈动作，恒 None（worker 走通用重试/报错链）。"""
        return None


def register(registry):
    registry["model.transport.register"](AnthropicMessagesTransport())
