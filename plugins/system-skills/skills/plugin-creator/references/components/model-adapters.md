---
description: Model Adapters（模型协议适配器）开发指南——matches/protocol_flags 契约、ProtocolFlags 全字段、优先级规则、完整模板与排障
---

# Model Adapters（模型协议适配器）组件开发

告诉 worker「当前模型配置该用什么协议行为」。**不读不写 `_valid_configs`**：Provider（providers 组件）管配置录入，ModelAdapter 只在运行时按 `llm_config` 打分解析协议。

一句话判据：**你的插件要不要让某个模型发请求的方式变得不一样？** 要，就写 adapter。

### 文件位置

```
your-plugin/
├── .drifox-plugin/plugin.json   ← components.model_adapters: true
└── model_adapters/
    ├── my_adapter.py
    └── _detectors.py            ← 可选，共享判定器
```

### 契约（2 个方法 + 1 个属性）

```python
class ModelAdapter(Protocol):
    id: str

    def matches(self, llm_config: Dict[str, Any]) -> int:
        """返回匹配优先级（0=不匹配，越大越优先）"""

    def protocol_flags(self, llm_config: Dict[str, Any]) -> ProtocolFlags:
        """返回该 llm_config 下的协议开关"""
```

`ModelAdapterRegistry.resolve(llm_config)` 遍历全部 adapter 取 `matches()` **最高分**。同分时后注册者胜。

### `ProtocolFlags` 全字段

契约（`app.plugins.contracts.model_adapter`，可 import）：

| 字段 | 类型 | 默认 | 作用 |
|---|---|---|---|
| `is_gemini` | bool | `False` | 走 Gemini 特殊处理路径 |
| `requires_reasoning_content` | bool | `False` | chat/completions 下要求回传 `reasoning_content`（DeepSeek thinking 强制） |
| `use_responses_api` | bool | `False` | 走 `/v1/responses`（**兼容读取，新代码用 `protocol`**） |
| `serializer_id` | str | `"openai"` | 消息序列化器选择。指向 `serializers/` 里注册的 id |
| `protocol` | str | `"openai"` | 端点协议形态，见下 |
| `replay_reasoning_text` | bool | `False` | Responses API 下把 assistant 的 reasoning 作为 `reasoning_text` item 回传。DeepSeek thinking 缺则 400 |
| `extra` | dict | `{}` | adapter 透传的 provider 状态（如 Code Assist 的 gcp project id）。协议无关方不读 |

#### `protocol` 的三种取值

| 值 | 请求通道 | 说明 |
|---|---|---|
| `"openai"` | `chat/completions` | OpenAI SDK `create` 调用。默认值 |
| `"responses"` | `/v1/responses` | OpenAI SDK `responses.create` |
| `"codeassist"` | Google Code Assist 原生 REST | `generateContent` 形态，OAuth Bearer。请求体由 `serializer_id` 对应序列化器产出 |

`extra["transport"]` 可以携带一个 `ProtocolTransport` 实例（或 id），worker 会把请求发出完全委托给它。见 `components/protocol-layer.md` §1。

### 优先级怎么定

`matches()` 返回 0 = 不匹配。正整数越大越优先。内置实现的分工：

| adapter | `id` | 优先级 | 命中条件 |
|---|---|---|---|
| DeepSeek 家族 | `deepseek-family` | 高 | 模型名含 deepseek 系关键词 |
| Gemini 家族 | `gemini-family` | 高 | 端点或模型名判定为 Gemini |
| OpenAI 家族 | `openai-family` | **1（兜底）** | 恒返回 1，任何配置都命中 |

你的 adapter 优先级只要 > 1 就能压在兜底之上。**别返回 1**，会和兜底同分，后注册者（系统插件）通常胜出，你的 adapter 静默失效。

想要「只在特定条件生效」就返回 0 或高分数：

```python
def matches(self, llm_config):
    base_url = str(llm_config.get("base_url") or "")
    if "my-provider.com" not in base_url:
        return 0            # 不匹配
    return 50               # 高优先级，压过兜底
```

### 完整模板

```python
# -*- coding: utf-8 -*-
"""MyProvider 协议适配器。

MyProvider 的 /v1/chat/completions 与 OpenAI 一致，但思考内容要求
以 reasoning_content 回传，否则 400。"""
from __future__ import annotations

from typing import Any, Dict

from app.plugins.contracts.model_adapter import ProtocolFlags


class MyProviderAdapter:
    id = "my-provider"

    def matches(self, llm_config: Dict[str, Any]) -> int:
        base_url = str(llm_config.get("base_url") or "").lower()
        model = str(llm_config.get("model") or "").lower()
        if "my-provider.com" in base_url or model.startswith("mp-"):
            return 100
        return 0

    def protocol_flags(self, llm_config: Dict[str, Any]) -> ProtocolFlags:
        return ProtocolFlags(
            requires_reasoning_content=True,   # 必须回传，否则 400
            protocol="openai",                 # 走 chat/completions
            serializer_id="openai",            # 消息形态同 OpenAI
        )


def register(registry):
    """插件注册入口，被 runtime_component_loader.scan_roots 调用。"""
    registry.register(MyProviderAdapter())
```

对应的 `plugin.json`：

```json
{
  "name": "my-provider-adapter",
  "version": "0.1.0",
  "components": { "model_adapters": true }
}
```

**共享判定器**：插件目录名是 kebab-case（含连字符），静态 `import` 写不出命名空间包路径。多个 adapter 要共享判定逻辑时用 `importlib`：

```python
from importlib import import_module
det = import_module("plugins.my_plugin.model_adapters._detectors")
```

`sys.modules` 缓存保证零重复开销。参考 `plugins/system-model-adapters/model_adapters/openai_family.py`。

### 与 serializer / transport 的分工

四层各管一件事，别混：

| 层 | 决定什么 | 组件 |
|---|---|---|
| ModelAdapter | **走哪个协议**（`protocol` + `extra["transport"]`） | 本文 |
| Serializer | **消息长什么样**（`serializer_id`） | `serializers.md` |
| Transport | **请求怎么发、响应怎么归一** | `protocol-layer.md` §1 |
| StreamSink | **事件如何驱动状态机** | `protocol-layer.md` §2 |

多数场景只写 adapter 就够：`protocol="openai"` + `serializer_id="openai"` 能覆盖 90% 的「兼容 OpenAI 但有细微差异」的服务商。

### 排障

| 症状 | 原因 |
|---|---|
| adapter 不生效 | `matches()` 返回 0，或返回 1 被系统兜底顶掉 |
| 改了 adapter 但行为不变 | worker 每次请求前 resolve，但已建 worker 可能持有旧 flags；开新会话验证 |
| 400 且报错提到 reasoning | `requires_reasoning_content` 或 `replay_reasoning_text` 没设对，看服务商要哪种形态 |
| 模型名打到别家端点 | 用了自定义 transport 且把 client 存进实例属性（多 worker 串了），见 `protocol-layer.md` §1 的无状态纪律 |
| 请求体格式不对 | `serializer_id` 指错，或指向的序列化器未注册（回退到 `openai`） |
| Code Assist 类服务 401 | `extra` 里没带 OAuth token 或 gcp project id |
| 热重载后旧 adapter 还在 | 注册表按 `id` 覆盖，确认 `id` 一致；不一致会并存 |

### 参考

**以下路径仅源码仓库可见**，装机环境里没有 `.py` 文件。

- 契约：`app/plugins/contracts/model_adapter.py`（可 import，`ProtocolFlags` 字段表已抄进本文）
- 注册表：`app/plugins/registries/model_adapter_registry.py`（可 import）
- 系统案例：`plugins/system-model-adapters/model_adapters/`（**装机环境可见**，含 `openai_family.py` / `gemini_family.py` / `deepseek_family.py` / `_detectors.py`）
- 相邻组件：`serializers.md`（消息形态）、`protocol-layer.md`（传输与流）
