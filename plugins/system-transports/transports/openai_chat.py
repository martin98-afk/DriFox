# -*- coding: utf-8 -*-
"""OpenAI chat/completions 协议传输器 — 系统插件实现（id="openai_chat"）。

职责边界（两层契约的第一层）：
- 请求组装：从 ModelExchange._build_api_request_kwargs 原地搬迁（extra_body / 思考参数
  映射 / bce 认证 / 服务商伪装头 / max_tokens 钳制），行为逐点等价
- 请求发出：OpenAI SDK chat.completions.create（httpx 客户端由 worker 注入）
- 响应归一：SDK chunk → StreamEvent（纯形状转换，零 worker 状态）
- 错误映射：classify_error 把「2013 tool result order」「Missing required arguments」
  映射为 heal kind，修复动作由 worker 执行（transport 不持有消息缓存）

不负责：状态机驱动（属 StreamEventSink）、重试/取消（属 worker）。
"""

from __future__ import annotations

import re
import sys
from typing import Any, Dict, Iterator, List, Optional

import httpx

from drifox_zero.sdk import cache_read_tokens, usage_field_value as field_value
from drifox_zero.sdk import current_request
from drifox_zero.sdk import StreamEvent
from drifox_zero.sdk import require_stream_finish
from drifox_zero.sdk import (
    PARAM_SCHEMA,
    extract_reasoning_delta,
    get_provider_profile,
    normalize_reasoning_effort,
    provider_quota_exclude_keys as QUOTA_EXCLUDE_KEYS,
    resolve_model_capabilities,
    build_openai_client,
)

_VALID_IDENTIFIER_PATTERN = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")

# 流式请求「等响应头」阶段的读超时。worker 注入的 client 默认 read=600s，
# 服务端保持连接却不回响应头时，create() 会静默阻塞到 600s——期间重试计数
# 停在上一次 attempt，UI 看起来像卡死。与 worker 首字空闲阈值（180s）同源：
# 流开始后由 worker 的空闲看门狗按 90s/180s 兜底，本超时只兜 create() 这段。
_STREAM_HEADERS_READ_TIMEOUT = 180.0

# =============================================================================
# OpenAI 系模型的请求参数形态（插件私有实现，不外溢到 sdk）
#
# gpt-5 起 chat/completions 弃用 max_tokens（只认 max_completion_tokens），
# 且推理模型拒绝 temperature / top_p（携带即 400 unknown_parameter）。
# 这类模型常以中转站私有 ID 出现（如 gpt-6.1-sol），models.dev 无覆盖、
# caps 链落空、family 落到 custom，只能按模型名版本号判定。
# 主程序侧 http_client 有一份等价实现（非插件调用路径），两处靠同一组单测约束。
# =============================================================================

# 从该主版本起改用 max_completion_tokens
_MAX_COMPLETION_MIN_SERIAL = 5.0

# 推理模型拒绝的采样参数（实测 gpt-6.1-sol：temperature / top_p 报 400，
# frequency_penalty / presence_penalty 正常受理，故只排除前两个）
_REASONING_REJECTED_PARAMS = frozenset({"temperature", "top_p"})

# OpenAI 推理模型的 reasoning_effort 合法档位（中转站无 models.dev 数据时的兜底，
# 避免用户存的 max / minimal 直发导致 400）
_OPENAI_REASONING_EFFORTS = ["low", "medium", "high", "xhigh"]

def _is_official_gemini_endpoint(llm_config: Dict[str, Any]) -> bool:
    """是否直连 Google 官方 Gemini 端点（只有它接受顶层 ``google`` 扩展字段）。

    聚合网关（如 opencode.ai/zen/*、各中转站）同样承载 gemini 模型，但自有 provider
    路由语义：顶层 ``google`` 会被拒，报 400 "google: cannot be represented by
    google; use scoped provider_options"（2026-11-19 实测 OpenCode Go）。
    故 Gemini 专有扩展字段只对官方端点下发，其余网关保持原请求形状。
    """
    url = str(llm_config.get("API_URL", "") or "").lower()
    return "generativelanguage.googleapis.com" in url

def _openai_model_serial(model: str) -> Optional[float]:
    """从 ``gpt-<主>.<次>`` 形态的模型名解出版本号；其他形态返回 None。

    只认紧跟 ``gpt-`` 的连续数字段：``gpt-6.1-sol`` → 6.1、``gpt-4o`` → 4、
    ``gpt-5-nano`` → 5、``chat-latest`` / ``claude-sonnet-5`` → None。
    """
    name = str(model or "").strip().lower()
    if not name.startswith("gpt-"):
        return None
    digits = []
    for ch in name[4:]:
        if ch.isdigit() or (ch == "." and digits):
            digits.append(ch)
            continue
        break
    serial = "".join(digits).rstrip(".")
    if not serial:
        return None
    try:
        return float(serial)
    except ValueError:
        return None

def _uses_max_completion_tokens(model: str) -> bool:
    """该模型是否只接受 ``max_completion_tokens``（旧 ``max_tokens`` 会 400）。"""
    name = str(model or "").strip().lower()
    if name.startswith(("o1", "o3")):
        return True
    serial = _openai_model_serial(name)
    return serial is not None and serial >= _MAX_COMPLETION_MIN_SERIAL

def _max_tokens_param_key(model: str) -> str:
    """输出上限在该模型上应使用的参数名。"""
    return "max_completion_tokens" if _uses_max_completion_tokens(model) else "max_tokens"

def _rejects_sampling_param(model: str, param: str) -> bool:
    """该模型是否拒绝指定采样参数（仅 temperature / top_p 属此列）。"""
    if param not in _REASONING_REJECTED_PARAMS:
        return False
    return _uses_max_completion_tokens(model)

def _unsupported_params(llm_config: Dict[str, Any]) -> frozenset:
    """服务商插件声明的请求参数黑名单（capabilities.unsupported_params）。

    「某家上游不收哪个字段」属服务商知识，由 providers 插件按 family 声明，
    transport 只做通用剔除，不按 provider 硬编码：Gemini 原生 generateContent
    没有 penalty 概念，OpenAI 兼容层会把未知字段透传给 protobuf 解析并报 400
    Unknown name，整个请求连正常内容一起被拒。
    """
    try:
        raw = get_provider_profile(llm_config).get("unsupported_params") or ()
    except Exception:
        return frozenset()
    return frozenset(str(k) for k in raw)

def _effort_values_for(model: str, values: Optional[List[str]] = None) -> List[str]:
    """思考等级合法档位：声明/models.dev 有值则用之，OpenAI 推理模型回退内置档位。"""
    if values:
        return list(values)
    return list(_OPENAI_REASONING_EFFORTS) if _uses_max_completion_tokens(model) else []

# 组装 extra_body 时排除的配置键（非 API 参数）
_CONFIG_ONLY_KEYS = {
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
    # capability_type 为 Task 4 在 _valid_configs 上附带的内存态派生键，
    # 非网关 API 参数；不排除会被通配分支直发，严格端点报 400 unknown parameter
    "capability_type",
}

# 采样参数：走 SDK 顶层参数（与 SubAgentExecutor 行为对齐），不进 extra_body；
# o1/o3 的 chat/completions 不接受采样参数，直接丢弃（详见 supports_streaming_for）
_SAMPLING_PARAMS = frozenset({"temperature", "top_p", "presence_penalty", "frequency_penalty"})


class OpenAIChatTransport:
    """chat/completions 传输器（请求组装 + SDK 流 + 事件归一）

    无状态实现：注册表返回的实例被全进程共享，per-request 资源（HTTP 客户端 /
    token 钳制函数）一律经 create_stream 入参传递，不写实例属性——写入即被其他
    worker 覆盖，导致请求打到别家服务商端点（模型名与端点错配 400）。
    """

    id = "openai_chat"
    supports_input_capture = True
    # 默认支持流式；模型级例外由 supports_streaming_for 按 llm_config 判定
    supports_streaming = True

    def supports_streaming_for(self, llm_config: Dict[str, Any]) -> bool:
        """模型级流式能力：o1/o3 系列（非 gpt-5+）的 chat/completions 不接受 stream 参数。

        worker 经 hasattr 探测本方法（可选能力），未实现时用类属性 supports_streaming。
        """
        model = str((llm_config or {}).get("模型名称", "") or "")
        if model.startswith("o1") or model.startswith("o3"):
            return False
        return True

    def __init__(self, client_factory=None, cap_max_tokens=None) -> None:
        """构造期注入（可选）：供插件独立使用场景（不依赖 worker）预先绑定资源。

        ⚠️ 注册表返回的实例全进程共享，worker 路径**不得**走这里——它已改为经
        create_stream(client=..., cap_max_tokens=...) 逐请求传入，与实例无关。
        本入参只在插件自己 new 一个 transport 自用时使用（如单测/脚本）。
        """
        self._client_factory = client_factory
        self._cap_max_tokens = cap_max_tokens

    def set_client_factory(self, factory) -> None:
        """兼容接口：旧版 worker 经 hasattr 探测后调用（写入实例属性）。

        ⚠️ **不可删除**：插件热重载即刻生效，主程序需重启。旧主程序 + 新插件是
        常态组合，删掉本方法会让旧 worker 的 hasattr 探测落空 → 不注入 →
        连接池/钳制双双失效（实测直接 400 code 1210）。新版 worker 不再调用本方法。

        副作用提醒：直接写共享实例属性，多 worker 并发会互相覆盖（模型名与端点
        错配 400 的根因）——旧 worker 路径由 worker 侧浅拷贝隔离兜底。
        """
        self._client_factory = factory

    def set_cap_max_tokens(self, cap) -> None:
        """兼容接口：旧版 worker 注入 token 上限钳制函数。同 set_client_factory，
        **不可删除**（旧主程序依赖 hasattr 探测到它才会注入，缺失即 400 code 1210）。"""
        self._cap_max_tokens = cap

    def _get_client(self, llm_config: Dict[str, Any]):
        if self._client_factory is not None:
            return self._client_factory()

        return build_openai_client(
            api_key=str(llm_config.get("API_KEY", "") or ""),
            base_url=llm_config.get("API_URL"),
            timeout=600.0,
        )

    # ---------- 请求组装（纯函数，便于单测） ----------

    def build_request_kwargs(self, llm_config: Dict[str, Any], cap_max_tokens=None) -> Dict[str, Any]:
        """llm_config → (model, extra_body, top_level)。采样参数走 SDK 顶层参数。

        与 ModelExchange._build_api_request_kwargs 逐点等价（含思考模式三分支、
        bce Basic 认证、服务商伪装头合并）；`cap_max_tokens` 为 per-request 传入的
        token 上限钳制函数（签名 (model, requested) -> int），缺省不做钳制。
        """
        if cap_max_tokens is None:
            cap_max_tokens = self._cap_max_tokens
        model = str(llm_config.get("模型名称", "gpt-4o") or "gpt-4o")
        extra_body: Dict[str, Any] = {}
        top_level: Dict[str, Any] = {}
        denied = _unsupported_params(llm_config)

        for cn_key, value in llm_config.items():
            if cn_key in _CONFIG_ONLY_KEYS or cn_key in QUOTA_EXCLUDE_KEYS():
                continue
            # 空值不发：老配置残留的空串键（如 server_id）过不了严格网关的参数白名单
            if value is None or value == "":
                continue
            meta = PARAM_SCHEMA.get(cn_key, {})
            en_key = meta.get("api_param")
            if not en_key and _VALID_IDENTIFIER_PATTERN.match(cn_key):
                en_key = cn_key
            if not en_key or en_key == "max_tokens":
                continue
            if en_key in denied:
                # 服务商声明不收该字段（如 Gemini 无 penalty 语义），静默丢弃：
                # 相近行为由上游默认值覆盖，发出去只会让整个请求 400
                continue
            if en_key in _SAMPLING_PARAMS:
                # 推理模型（o1/o3 及 gpt-5+）拒绝 temperature / top_p，携带即 400；
                # frequency_penalty / presence_penalty 正常受理，按参数逐个判定
                if _rejects_sampling_param(model, en_key):
                    continue
                top_level[en_key] = value
                continue
            extra_body[en_key] = value

        # P1-21 语义拆分：「最大输出」是唯一的输出上限键（api_param="max_tokens"）；
        # 「最大Token」只作上下文窗口，不再直发。旧值不回退——用户没填「最大输出」
        # 时不发上限参数，由服务端按模型默认处理（配合 worker 侧 caps 链兜底）。
        # gpt-5+ / o 系只认 max_completion_tokens，发 max_tokens 直接 400。
        max_output = llm_config.get("最大输出")
        # 空串是未填写的存量值（参数页曾以 "" 落盘），视为未设置：发出会被网关 422
        # （max_tokens 期望 u32 收到 ""）。口径与 resolve_max_output_tokens 一致。
        if max_output in (None, ""):
            max_output = llm_config.get("max_new_tokens")
        if max_output not in (None, ""):
            capped = cap_max_tokens(model, max_output) if callable(cap_max_tokens) else max_output
            extra_body[_max_tokens_param_key(model)] = capped

        self._apply_thinking(extra_body, llm_config, model)
        self._normalize_effort_in_body(extra_body, llm_config, model)

        # 认证头由 worker 统一组装（_build_auth_headers：bce + 服务商伪装头）后经
        # create_stream(auth_headers=...) 注入——transport 不重复实现认证逻辑，
        # 保持「协议形状转换」单一职责。
        return {
            "model": model,
            "extra_body": extra_body,
            "top_level": top_level,
        }

    @staticmethod
    def _normalize_effort_in_body(extra_body: Dict[str, Any], llm_config: Dict[str, Any], model: str) -> None:
        """思考等级非法值收口：通用参数循环会把「思考等级」按 api_param 直接写进
        extra_body["reasoning_effort"]，绕过了 _apply_thinking 的归一化分支。

        中转站私有 ID（如 gpt-6.1-sol）无 models.dev 档位数据，用户存的 max /
        minimal 会原样发出并触发 400。此处对最终 body 再做一次收敛，覆盖所有写入路径。
        """
        if "reasoning_effort" not in extra_body:
            return
        caps = resolve_model_capabilities(llm_config)
        values = _effort_values_for(model, caps.get("reasoning_effort_values"))
        if not values:
            return
        extra_body["reasoning_effort"] = normalize_reasoning_effort(extra_body["reasoning_effort"], values)

    @staticmethod
    def _apply_thinking(extra_body: Dict[str, Any], llm_config: Dict[str, Any], model: str) -> None:
        """思考模式映射（通用逻辑，不按 family 硬编码）——等价搬迁自 worker。

        P1-9 批 d：能力查询改走 resolve 链——声明_思考参数/声明_思考强度
        非空时压制 caps/family 自动链（supports_thinking 场景由 worker 侧收口，
        此处 t_param 与 effort values 必须与判定同源）。
        """
        thinking_mode = llm_config.get("思考模式")
        if thinking_mode is None:
            return
        # resolve 链（含 provider 分区精确查）：声明层 > caps > family
        caps = resolve_model_capabilities(llm_config)
        t_param = caps.get("thinking_param")
        enable_value = caps.get("thinking_enable_value", "enabled")
        if not t_param:
            t_param = get_provider_profile(llm_config).get("thinking_param")

        # Gemini 官方端点特化（2026-11-19 实测）：
        # 1) 兼容层默认只回最终答案，思考摘要必须显式请求 include_thoughts；
        #    该字段与 reasoning_effort 语义正交（前者=是否返回摘要，后者=想多久），
        #    不触发官方「reasoning_effort 与 thinking_level/thinking_budget 互斥」约束。
        # 2) 顶层 thinking_budget / thinking 会被 protobuf 直接拒（Unknown name），
        #    预算型模型（2.5 系）改走 reasoning_effort（官方有 low/medium/high 映射）。
        # 聚合网关不认这些扩展，传入即 400，故只对官方端点生效。
        if _is_official_gemini_endpoint(llm_config):
            extra_body.pop("thinking_budget", None)
            if thinking_mode is True:
                google = extra_body.get("google")
                if not isinstance(google, dict):
                    google = {}
                    extra_body["google"] = google
                thinking_config = google.get("thinking_config")
                if not isinstance(thinking_config, dict):
                    thinking_config = {}
                    google["thinking_config"] = thinking_config
                thinking_config["include_thoughts"] = True
            if t_param == "thinking_budget":
                t_param = "reasoning_effort"
            if thinking_mode is not True:
                # 上游不接受顶层 thinking:disabled（同样 Unknown name 400）。
                # Gemini 3/4 本就无法关闭思考；2.5 需 reasoning_effort=none，
                # 走档位归一化会被收敛成 low，故此处静默不发，保留上游默认。
                extra_body.pop("thinking", None)
                return

        if thinking_mode is True:
            if t_param == "thinking":
                extra_body["thinking"] = {"type": enable_value}
                extra_body.pop("reasoning_effort", None)
                extra_body.pop("thinking_budget", None)
            elif t_param == "thinking_budget":
                extra_body["thinking_budget"] = llm_config.get("思考预算", 4096)
                extra_body.pop("reasoning_effort", None)
                extra_body.pop("thinking", None)
            elif t_param == "reasoning_effort":
                if "reasoning_effort" not in extra_body:
                    extra_body["reasoning_effort"] = normalize_reasoning_effort(
                        llm_config.get("思考等级", "medium"),
                        _effort_values_for(model, caps.get("reasoning_effort_values")),
                    )
                extra_body.pop("thinking", None)
                extra_body.pop("thinking_budget", None)
        else:  # False - 关闭思考
            extra_body["thinking"] = {"type": "disabled"}
            extra_body.pop("thinking_budget", None)
            extra_body.pop("reasoning_effort", None)

    # ---------- 请求发出（ProtocolTransport 契约） ----------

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
        """返回产出 StreamEvent 的迭代器（惰性：调用时立即发请求，迭代时拉取 chunk）。

        api_messages：worker 已完成序列化（且可能经自愈修正）的 API 格式消息。
        传入时直接使用（跳过内部序列化），避免与 worker 的 _api_messages_cache /
        自愈修正结果不一致；为 None 时按 messages 自行序列化（独立使用场景）。

        client / cap_max_tokens：per-request 资源（worker 逐请求传入）。为 None 时
        回退构造期注入值（插件独立使用场景），再回退默认行为（自建客户端 / 不钳制）。
        """
        if client is None:
            client = self._get_client(llm_config)
        kwargs = self.build_request_kwargs(llm_config, cap_max_tokens=cap_max_tokens)
        if api_messages is None:
            api_messages = messages
        req_kwargs: Dict[str, Any] = {
            "model": kwargs["model"],
            "messages": api_messages,
            # 模型级流式判定（o1/o3 不接受 stream）；worker 也会同步 stream=False
            "stream": self.supports_streaming_for(llm_config),
        }
        # 采样参数（temperature/top_p 等）走 SDK 顶层参数（见 build_request_kwargs）
        req_kwargs.update(kwargs.get("top_level") or {})
        # 只向已支持的官方流式接口请求末包用量，保留用户显式配置与第三方网关契约。
        base = str(llm_config.get("API_URL") or "").strip().rstrip("/")
        if (
            req_kwargs["stream"]
            and (
                base in ("https://api.openai.com/v1", "https://api.deepseek.com", "https://api.deepseek.com/v1")
                or (base == "https://api.minimax.chat/v1" and kwargs["model"] == "DeepSeek-Flash")
            )
            and "stream_options" not in kwargs["extra_body"]
        ):
            req_kwargs["stream_options"] = {"include_usage": True}
        if kwargs["extra_body"]:
            req_kwargs["extra_body"] = kwargs["extra_body"]
        # 认证头全部来自 worker 注入（唯一组装点）；独立使用时无认证头
        if auth_headers:
            req_kwargs["extra_headers"] = dict(auth_headers)
        if tools:
            req_kwargs["tools"] = tools
        control = current_request()
        if turn := getattr(control, "transport_session", None):
            if getattr(turn, "cache_key", None) and "prompt_cache_key" not in _unsupported_params(llm_config):
                req_kwargs.setdefault("extra_body", {}).setdefault("prompt_cache_key", turn.cache_key)
            req_kwargs["messages"] = turn.prepare_images(req_kwargs["messages"], control)
        if control:
            control.claim()
        if req_kwargs["stream"] or control:
            limit = _STREAM_HEADERS_READ_TIMEOUT if req_kwargs["stream"] else 600.0
            if control:
                limit = min(limit, control.remaining())
            req_kwargs["timeout"] = httpx.Timeout(limit, connect=min(60.0, limit))
        if request_observer is not None:
            request_observer(req_kwargs)
        response = client.chat.completions.create(**req_kwargs)
        events = self.to_events(response)
        if req_kwargs["stream"]:
            events = iter(require_stream_finish(events))
        return _EventStream(events, response)

    # ---------- 响应归一（纯形状转换，零 worker 状态） ----------

    def to_events(self, chunks) -> Iterator[StreamEvent]:
        """OpenAI SDK 响应 → StreamEvent 流（chunk 流 / 非流式 completion 二选一）。

        流式（Stream 迭代器）覆盖形状（每种都有对应单测）：
        - 空 choices + usage（部分模型 usage 在独立 chunk）
        - delta.content → content_delta
        - delta.reasoning_content → reasoning_delta
        - delta.tool_calls：首 chunk 带 id+name，后续 chunk 仅 index+arguments
        - thought_signature 透传（Gemini 多轮必需）
        - finish_reason → finish（None 不发）

        非流式（stream=False，o1/o3 系列）：ChatCompletion 单对象，归一见
        _completion_to_events。判据：响应对象自身携带 list 型 choices
        （chunk 流迭代器无该属性，不会被误判）。
        """
        if isinstance(getattr(chunks, "choices", None), list):
            yield from self._completion_to_events(chunks)
            if usage := getattr(chunks, "usage", None):
                yield self._usage_event(usage)
            # 保持成功单对象的既有事件形状，异常结束与流式共用接收器的截断和过滤提示。
            choices = chunks.choices
            reason = getattr(choices[0], "finish_reason", None) if choices else None
            if reason in ("length", "content_filter"):
                yield StreamEvent(type="finish", finish_reason=reason)
            return
        # 仅识别已加载的标准 SDK 类型，不让插件发现或其它客户端额外导入 openai。
        sdk = sys.modules.get("openai.types.chat.chat_completion_chunk")
        choice_delta = getattr(sdk, "ChoiceDelta", None)
        if not hasattr(choice_delta, "model_extra"):
            choice_delta = None

        for chunk in chunks:
            choices = getattr(chunk, "choices", None) or []
            usage = getattr(chunk, "usage", None)
            if not choices:
                if usage:
                    yield self._usage_event(usage)
                continue

            choice = choices[0]
            delta = getattr(choice, "delta", None)
            finish_reason = getattr(choice, "finish_reason", None)

            if delta is not None:
                content = getattr(delta, "content", None) or getattr(delta, "refusal", None)
                if content:
                    yield StreamEvent(type="content_delta", text=content)

                # Pydantic 每次读取不存在的可选字段都要走异常路径。标准增量的声明字段
                # 和网关扩展分别保存在实例字典和 model_extra。子类仍按原属性协议取值。
                if type(delta) is choice_delta:
                    extra = delta.model_extra
                    fields = vars(delta)
                    reasoning = extract_reasoning_delta({**extra, **fields} if extra else fields)
                else:
                    reasoning = extract_reasoning_delta(delta)
                if reasoning:
                    yield StreamEvent(type="reasoning_delta", text=reasoning)

                for tc in getattr(delta, "tool_calls", None) or []:
                    tc_id = getattr(tc, "id", "") or ""
                    tc_index = getattr(tc, "index", None)
                    index = int(tc_index) if isinstance(tc_index, int) else -1
                    func = getattr(tc, "function", None)
                    name = (getattr(func, "name", "") if func is not None else "") or ""
                    args = (getattr(func, "arguments", "") if func is not None else "") or ""
                    signature = getattr(tc, "thought_signature", "") or ""
                    if name:
                        # 首 chunk：带 id + name（args 可能为空）
                        yield StreamEvent(
                            type="tool_call_begin",
                            tool_call_id=tc_id,
                            name=name,
                            thought_signature=signature,
                            index=index,
                        )
                    if args:
                        yield StreamEvent(
                            type="tool_args_delta",
                            tool_call_id=tc_id,
                            name=name,
                            text=args,
                            index=index,
                        )

            if usage:
                yield self._usage_event(usage)
            if finish_reason:
                yield StreamEvent(type="finish", finish_reason=str(finish_reason))

    @classmethod
    def _completion_to_events(cls, response: Any) -> Iterator[StreamEvent]:
        """stream=False 的 ChatCompletion 单对象 → StreamEvent（o1/o3 等非流式通道）。

        与流式路径同构：tool_call 归一为 begin+args_delta 对（sink 按 begin 建
        buffer、args 走既有 JSON 解析路径）。用量和异常结束状态由 to_events 统一补齐。
        """
        choices = getattr(response, "choices", None) or []
        if not choices:
            return
        message = getattr(choices[0], "message", None)
        if message is None:
            return
        reasoning = extract_reasoning_delta(message)
        if reasoning:
            # 思考先于正文 emit，保持 UI 思考块在前
            yield StreamEvent(type="reasoning_delta", text=reasoning)
        content = getattr(message, "content", None) or getattr(message, "refusal", None)
        if content:
            yield StreamEvent(type="content_delta", text=content)
        for tc in getattr(message, "tool_calls", None) or []:
            func = getattr(tc, "function", None)
            name = (getattr(func, "name", "") if func is not None else "") or ""
            if not name:
                # 无名的完整调用无法建 buffer（与流式孤立 delta 同规则），跳过
                continue
            args = (getattr(func, "arguments", "") if func is not None else "") or ""
            tc_index = getattr(tc, "index", None)
            index = int(tc_index) if isinstance(tc_index, int) else -1
            tc_id = (getattr(tc, "id", "") or "") or (f"index_{index}" if index != -1 else "completion_0")
            signature = getattr(tc, "thought_signature", "") or ""
            yield StreamEvent(
                type="tool_call_begin",
                tool_call_id=tc_id,
                name=name,
                thought_signature=signature,
                index=index,
            )
            if args:
                yield StreamEvent(
                    type="tool_args_delta",
                    tool_call_id=tc_id,
                    name=name,
                    text=args,
                    index=index,
                )

    @staticmethod
    def _usage_event(usage: Any) -> StreamEvent:
        usage_dict: Dict[str, Any] = {
            key: field_value(usage, key, 0) or 0 for key in ("prompt_tokens", "completion_tokens", "total_tokens")
        }
        if (cached := cache_read_tokens(usage)) is not None:
            usage_dict["prompt_tokens_details"] = {"cached_tokens": cached}
        if (amount := field_value(usage, "cost_usd")) is not None:
            usage_dict["cost_usd"] = amount
        return StreamEvent(type="usage", usage=usage_dict)

    # ---------- 错误映射（自愈 kind，修复动作由 worker 执行） ----------

    @staticmethod
    def classify_error(error_str: str) -> Optional[str]:
        """OpenAI 错误串 → heal kind（None = 无需自愈）"""
        lowered = error_str.lower()
        if "2013" in error_str or "tool call result does not follow tool call" in lowered:
            return "tool_order"
        if "missing required arguments" in lowered or "missing a required argument" in lowered:
            return "missing_args"
        return None


class _EventStream:
    """StreamEvent 迭代器 + close()（worker 的 _finish_stream_response 会调 close）"""

    def __init__(self, events: Iterator[StreamEvent], response: Any) -> None:
        self._events = events
        self._response = response

    def __iter__(self) -> Iterator[StreamEvent]:
        return self._events

    def close(self) -> None:
        try:
            if self._response is not None:
                self._response.close()
        except Exception:
            pass


def register(registry):
    """插件注册入口（transports 组件，runtime_component_loader 扫描调用）"""
    registry["model.transport.register"](OpenAIChatTransport())
