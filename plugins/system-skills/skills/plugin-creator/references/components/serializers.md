---
description: Serializers（消息序列化器）开发指南——serialize 三入口契约、SerializeContext/Result 字段、注册方式、完整模板与排障
---

# Serializers（消息序列化器）组件开发

把主程序内部的统一消息格式翻译成某个协议要求的 API 消息形态。

一句话判据：**你的服务商的消息体与 OpenAI 不一样，但走的还是 chat/completions？** 是，就写 serializer。如果连请求通道都不同，那是 adapter + transport 的活。

### 文件位置

```
your-plugin/
├── .drifox-plugin/plugin.json   ← components.serializers: true
└── serializers/
    ├── my_serializer.py
    └── README.md               ← 可选
```

### 三层入口（都要实现）

契约（`app.plugins.contracts.message_serializer`，可 import）：

```python
class MessageSerializer(Protocol):
    id: str

    def serialize(self, messages, ctx) -> SerializeResult:
        """单入口：按 ctx.flags.use_responses_api 路由到 chat/responses 形态（Phase C）"""

    def serialize_messages(self, messages, ctx) -> List[Dict]:
        """内部消息列表 → chat/completions API 消息列表"""

    def serialize_responses(self, messages, ctx) -> tuple:
        """内部消息列表 → (input_items, instructions)"""
```

**为什么要三个**：worker 现在只调 `serialize()` 单入口，但前两个方法仍是对外契约的一部分，测试和其他调用方直接调它们。只实现 `serialize()` 会过不了验证。

### `SerializeContext`

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `supports_vision` | bool | `True` | 模型是否支持视觉。由 worker 从 provider 元数据查询后注入，**不放在 ProtocolFlags 里**——那是模型能力不是协议特判 |
| `flags` | `ProtocolFlags` | 默认实例 | ModelAdapter 解析出的协议开关 |

`ctx.flags` 里常用的：
- `use_responses_api` → 决定 `serialize()` 走哪条分支
- `is_gemini` → Gemini 特殊处理
- `requires_reasoning_content` → chat 形态是否回传 `reasoning_content`
- `replay_reasoning_text` → responses 形态是否回传 `reasoning_text` item
- `extra` → adapter 透传的 provider 状态

### `SerializeResult`

| 字段 | 类型 | 何时填 |
|---|---|---|
| `messages` | `List[Dict]` | chat/completions 形态 |
| `input_items` | `List[Dict]` | responses 形态 |
| `instructions` | `str` | responses 形态的 system 指令 |
| `extra` | `Dict` | 非消息体载荷（如 Code Assist 的 `systemInstruction`）。协议无关方不读 |

未使用的形态字段保持空默认值。`serialize()` 内部按 `ctx.flags.use_responses_api` 二选一填。

### 完整模板

```python
# -*- coding: utf-8 -*-
"""MyProvider 消息序列化器。

MyProvider 的 chat/completions 与 OpenAI 一致，但：
1. system 消息必须放进 messages 首位的 {"role": "system"}，不支持独立字段
2. 图片走 {"type": "image_url", "image_url": {"url": "data:..."}}
3. 不支持 content 为纯字符串，必须是 block 列表
"""
from __future__ import annotations

import base64
import json
from typing import Any, Dict, List

from app.plugins.contracts.message_serializer import (
    SerializeContext,
    SerializeResult,
)


class MyProviderSerializer:
    id = "my-provider"

    # ── 单入口 ──
    def serialize(self, messages: List[Dict[str, Any]], ctx: SerializeContext) -> SerializeResult:
        # MyProvider 不支持 /v1/responses，恒走 chat 形态
        return SerializeResult(messages=self.serialize_messages(messages, ctx))

    # ── chat/completions 形态 ──
    def serialize_messages(
        self, messages: List[Dict[str, Any]], ctx: SerializeContext
    ) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for msg in messages:
            role = msg.get("role")
            content = msg.get("content")

            if role == "tool":
                out.append({
                    "role": "tool",
                    "tool_call_id": msg.get("tool_call_id", ""),
                    "content": self._flatten(content),
                })
                continue

            item: Dict[str, Any] = {
                "role": role,
                "content": self._to_blocks(content, ctx),
            }
            if msg.get("tool_calls"):
                item["tool_calls"] = msg["tool_calls"]
            if ctx.flags.requires_reasoning_content and msg.get("reasoning_content"):
                item["reasoning_content"] = msg["reasoning_content"]
            out.append(item)
        return out

    # ── responses 形态（本插件不支持，返回空）──
    def serialize_responses(
        self, messages: List[Dict[str, Any]], ctx: SerializeContext
    ) -> tuple:
        # 契约要求实现，但 MyProvider 不走 /v1/responses。
        # 返回空结构比抛 NotImplementedError 安全：调用方不会崩。
        return [], ""

    # ── 内部辅助 ──
    def _to_blocks(self, content: Any, ctx: SerializeContext) -> List[Dict[str, Any]]:
        """把内部 content 统一转成 block 列表（MyProvider 不接受纯字符串）"""
        if isinstance(content, str):
            return [{"type": "text", "text": content}]
        if isinstance(content, list):
            blocks = []
            for item in content:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "text":
                    blocks.append({"type": "text", "text": item.get("text", "")})
                elif item.get("type") in ("image_url", "image") and ctx.supports_vision:
                    blocks.append({"type": "image_url", "image_url": {"url": self._img_url(item)}})
                # 不认识的类型跳过，不传下去（否则服务商 400）
            return blocks
        return [{"type": "text", "text": str(content or "")}]

    @staticmethod
    def _img_url(item: Dict[str, Any]) -> str:
        if item.get("type") == "image_url":
            inner = item.get("image_url")
            return inner.get("url", "") if isinstance(inner, dict) else str(inner or "")
        # image 类型：base64 拼 data URI
        src = item.get("source") or {}
        if isinstance(src, dict) and src.get("data"):
            media = src.get("media_type") or "image/png"
            data = src["data"]
            if isinstance(data, bytes):
                data = base64.b64encode(data).decode()
            return f"data:{media};base64,{data}"
        return ""

    @staticmethod
    def _flatten(content: Any) -> str:
        """tool 消息的 content 必须是纯文本"""
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n".join(
                item.get("text", "")
                for item in content
                if isinstance(item, dict) and item.get("type") == "text"
            )
        return "" if content is None else json.dumps(content, ensure_ascii=False)


def register(registry):
    """插件注册入口，被 runtime_component_loader.scan_roots 调用。"""
    registry.register(MyProviderSerializer())
```

`plugin.json`：

```json
{
  "name": "my-provider-serializer",
  "version": "0.1.0",
  "components": { "serializers": true }
}
```

让 adapter 指向它：

```python
# model_adapters/my_adapter.py
def protocol_flags(self, llm_config):
    return ProtocolFlags(serializer_id="my-provider", protocol="openai")
```

### 内部消息格式速查

你要处理的是主程序内部格式，字段大致是：

| 字段 | 说明 |
|---|---|
| `role` | `system` / `user` / `assistant` / `tool` |
| `content` | 字符串，或 block 列表 |
| `content[i].type` | `text` / `image_url` / `input_image` / `image` / `image_ref` |
| `tool_calls` | assistant 发起的工具调用数组 |
| `tool_call_id` | tool 消息对应的调用 id |
| `reasoning_content` | 思考内容（DeepSeek 系等） |

消息归一化不用自己写。`app.plugins.sdk` 的稳定面里有四个相关函数（装机环境可用）：

```python
from app.plugins.sdk import (
    append_text_block,
    extract_reasoning_delta,
    messages_to_responses_input,
    tools_to_responses,
)
```

默认序列化器就是复用这些 + 契约里的 dataclass 组合出来的。如果你要做的事只是「改一点字段形态」，先看这些函数能不能直接用。

### 三条实现纪律

**1. 不认识的 block 类型 skip，别透传**

服务商收到不认识的 type 会 400。默认序列化器对未匹配的项直接不 append。

**2. 空 content 的 user 消息可以丢**

```python
if api_message.get("role") == "user" and not api_message.get("content"):
    continue
```

有些服务商拒绝空 user 消息。

**3. `serialize_responses` 即使不支持也要返回空结构**

返回 `([], "")` 比 `raise NotImplementedError` 安全。调用方按 `use_responses_api` 路由，正常情况下不会走到，但契约测试会调它。

### 排障

| 症状 | 原因 |
|---|---|
| 服务商 400 且报 content 类型错 | 没把字符串转成 block 列表 |
| 图片不显示 | `ctx.supports_vision` 为 False 时被跳过，或 data URI 拼错 |
| 思考内容丢了 | `ctx.flags.requires_reasoning_content` 为 True 但没写 `reasoning_content` |
| tool 消息报错 | `content` 不是纯字符串（某些服务商要求扁平化） |
| system prompt 没生效 | 你的序列化器把 system 消息塞进了 `instructions` 但走的是 chat 形态 |
| 注册后行为没变 | adapter 的 `serializer_id` 没指向你的 id，仍解析到 `openai` |
| 回退到了默认 | 你的 id 未注册或注册时抛错，注册表回退 `"openai"` |

### 参考

**以下路径仅源码仓库可见**，装机环境里没有 `.py` 文件。

- 契约：`app/plugins/contracts/message_serializer.py`（可 import，字段表已抄进本文）
- 默认实现：`plugins/system-serializers/serializers/openai.py`（**装机环境可见**，249 行含 `_to_api_message` 全分支，是最好的学习材料）
- 注册表：`app/plugins/registries/serializer_registry.py`（可 import）
- 可用 SDK 面：见 `plugin-surface.md` 的「77 个稳定 SDK 符号」
- 相邻组件：`model-adapters.md`（决策层）、`protocol-layer.md`（传输层）
