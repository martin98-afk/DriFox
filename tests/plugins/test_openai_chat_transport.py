# -*- coding: utf-8 -*-
"""openai_chat transport 单测：SDK chunk → StreamEvent 形状转换（纯函数，零 worker 状态）。

插件目录非包，按路径 importlib 加载（对齐运行时真实加载方式）。
"""

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

_PLUGIN = Path(__file__).resolve().parent.parent.parent / "plugins" / "system-transports"
_MODULE_PATH = _PLUGIN / "transports" / "openai_chat.py"


def _load():
    spec = importlib.util.spec_from_file_location("openai_chat_transport_test", _MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mod():
    return _load()


@pytest.fixture(scope="module")
def transport(mod):
    return mod.OpenAIChatTransport()


def _chunk(content=None, tool_calls=None, finish_reason=None, reasoning=None, usage=None, choices_empty=False):
    delta = SimpleNamespace(content=content, tool_calls=tool_calls, reasoning_content=reasoning)
    if choices_empty:
        return SimpleNamespace(choices=[], usage=usage)
    return SimpleNamespace(
        choices=[SimpleNamespace(delta=delta, finish_reason=finish_reason, index=0)],
        usage=usage,
    )


def _tc(index=0, tc_id=None, name=None, arguments=None, thought_signature=None):
    func = SimpleNamespace(name=name, arguments=arguments)
    return SimpleNamespace(index=index, id=tc_id, function=func, thought_signature=thought_signature)


def _delta_chunk(**delta_fields):
    """任意 delta 字段形状：模拟各厂商 SSE chunk（未声明的字段视为缺失）"""
    delta = SimpleNamespace(**delta_fields)
    return SimpleNamespace(
        choices=[SimpleNamespace(delta=delta, finish_reason=None, index=0)],
        usage=None,
    )


def _message_completion(**message_fields):
    """任意 message 字段形状：模拟 stream=False 的 ChatCompletion 单对象"""
    message = SimpleNamespace(**message_fields)
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=None)


# ---------- 1. 纯文本 + finish ----------


def test_text_delta_and_finish(transport):
    events = list(transport.to_events([_chunk(content="你好"), _chunk(finish_reason="stop")]))
    assert [(e.type, e.text) for e in events if e.type == "content_delta"] == [("content_delta", "你好")]
    assert events[-1].type == "finish" and events[-1].finish_reason == "stop"


# ---------- 2. 空 choices 仍读 usage ----------


def test_empty_choices_still_emits_usage(transport):
    usage = SimpleNamespace(prompt_tokens=1, completion_tokens=2, total_tokens=3)
    events = list(transport.to_events([_chunk(choices_empty=True, usage=usage)]))
    assert len(events) == 1 and events[0].type == "usage"
    assert events[0].usage == {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3}


# ---------- 2b. usage 携带缓存明细时透传 prompt_tokens_details（命中率统计依赖） ----------


def test_usage_passes_through_prompt_tokens_details(transport):
    details = SimpleNamespace(cached_tokens=1024)
    usage = SimpleNamespace(prompt_tokens=5000, completion_tokens=2, total_tokens=5002, prompt_tokens_details=details)
    events = list(transport.to_events([_chunk(choices_empty=True, usage=usage)]))
    assert events[0].type == "usage"
    assert events[0].usage["prompt_tokens_details"] == {"cached_tokens": 1024}
    # 无明细时不产出该键（保持向后兼容的精确形状）
    plain = SimpleNamespace(prompt_tokens=1, completion_tokens=2, total_tokens=3)
    events2 = list(transport.to_events([_chunk(choices_empty=True, usage=plain)]))
    assert "prompt_tokens_details" not in events2[0].usage


# ---------- 3. 工具调用：首 chunk 带 id+name，后续仅 index+arguments ----------


def test_tool_call_begin_then_args_delta(transport):
    events = list(
        transport.to_events(
            [
                _chunk(tool_calls=[_tc(index=0, tc_id="call_1", name="run", arguments="")]),
                _chunk(tool_calls=[_tc(index=0, arguments='{"a"')]),
                _chunk(tool_calls=[_tc(index=0, arguments=":1}")]),
            ]
        )
    )
    begins = [e for e in events if e.type == "tool_call_begin"]
    deltas = [e for e in events if e.type == "tool_args_delta"]
    assert len(begins) == 1 and begins[0].name == "run" and begins[0].tool_call_id == "call_1"
    assert [d.text for d in deltas] == ['{"a"', ":1}"]


# ---------- 4. thought_signature 透传（Gemini 多轮必需） ----------


def test_thought_signature_passthrough(transport):
    events = list(transport.to_events([_chunk(tool_calls=[_tc(tc_id="c1", name="t", thought_signature="SIG==")])]))
    begin = [e for e in events if e.type == "tool_call_begin"][0]
    assert begin.thought_signature == "SIG=="


# ---------- 5. reasoning_content ----------


def test_reasoning_delta(transport):
    events = list(transport.to_events([_chunk(reasoning="思考中")]))
    assert events[0].type == "reasoning_delta" and events[0].text == "思考中"


@pytest.mark.parametrize(
    "delta_fields, expected",
    [
        ({"reasoning": "OpenRouter 思考"}, "OpenRouter 思考"),
        (
            {"reasoning_details": [{"type": "reasoning.text", "text": "结构化思考", "index": 0}]},
            "结构化思考",
        ),
        (
            {"reasoning_details": [{"type": "reasoning.summary", "summary": "摘要思考", "index": 0}]},
            "摘要思考",
        ),
        # 网关常同时下发两个同义字段：只取其一，避免思考内容重复计入
        (
            {
                "reasoning": "归一化思考",
                "reasoning_details": [{"type": "reasoning.text", "text": "归一化思考"}],
            },
            "归一化思考",
        ),
    ],
)
def test_reasoning_vendor_fields(transport, delta_fields, expected):
    """国外模型/网关的思考字段必须归一成 reasoning_delta（a6946c9f5 搬迁回归）"""
    events = list(transport.to_events([_delta_chunk(**delta_fields)]))
    assert [(e.type, e.text) for e in events] == [("reasoning_delta", expected)]


def test_reasoning_vendor_fields_non_stream(transport):
    """stream=False 通道同字段对称覆盖（o1/o3 单对象）"""
    events = list(transport.to_events(_message_completion(reasoning="非流式思考", content="答")))
    assert [(e.type, e.text) for e in events] == [("reasoning_delta", "非流式思考"), ("content_delta", "答")]

# ---------- 5b. Gemini 思考摘要请求（include_thoughts） ----------

def test_gemini_thinking_requests_thought_summaries(transport, mod, monkeypatch):
    """Gemini 思考开启时必须显式请求思考摘要。

    兼容层默认只回最终答案（2026-11-19 实测：11 条 gemini assistant 消息
    reasoning_content 全空，而同库 glm/deepseek 正常）。include_thoughts 与
    reasoning_effort 语义正交，可同时下发。
    """
    monkeypatch.setattr(
        mod,
        "resolve_model_capabilities",
        lambda cfg: {"thinking_param": "reasoning_effort", "reasoning_effort_values": ["low", "medium", "high"]},
    )
    monkeypatch.setattr(mod, "get_provider_profile", lambda cfg: {"family": "gemini"})
    out = transport.build_request_kwargs(
        {"API_URL": "https://generativelanguage.googleapis.com/v1beta/openai/", "模型名称": "gemini-4-hydrogen", "思考模式": True, "思考等级": "high"}
    )
    assert out["extra_body"]["google"]["thinking_config"]["include_thoughts"] is True
    assert out["extra_body"]["reasoning_effort"] == "high"

def test_gemini_thinking_off_skips_thought_summaries(transport, mod, monkeypatch):
    """思考关闭时不请求摘要，也不发非法顶层 thinking 字段（端点会 400）"""
    monkeypatch.setattr(mod, "resolve_model_capabilities", lambda cfg: {"thinking_param": "reasoning_effort"})
    monkeypatch.setattr(mod, "get_provider_profile", lambda cfg: {"family": "gemini"})
    out = transport.build_request_kwargs(
        {"API_URL": "https://generativelanguage.googleapis.com/v1beta/openai/", "模型名称": "gemini-4-hydrogen", "思考模式": False}
    )
    assert "google" not in out["extra_body"]
    assert "thinking" not in out["extra_body"]
    assert "reasoning_effort" not in out["extra_body"]

def test_gemini_budget_param_rewritten_to_effort(transport, mod, monkeypatch):
    """预算型模型（2.5）不发顶层 thinking_budget：端点报 Unknown name，改走 reasoning_effort。

    官方映射：reasoning_effort low/medium/high → 2.5 的 1024/8192/24576。
    用户已存的「思考预算」值在 gemini 路径被丢弃（顶层非法），等级改由思考等级决定。
    """
    monkeypatch.setattr(mod, "resolve_model_capabilities", lambda cfg: {"thinking_param": "thinking_budget"})
    monkeypatch.setattr(mod, "get_provider_profile", lambda cfg: {"family": "gemini"})
    out = transport.build_request_kwargs(
        {
            "API_URL": "https://generativelanguage.googleapis.com/v1beta/openai/", 
            "模型名称": "gemini-2.5-pro",
            "思考模式": True,
            "思考预算": 8192,
            "思考等级": "medium",
        }
    )
    assert "thinking_budget" not in out["extra_body"]
    assert out["extra_body"]["reasoning_effort"] == "medium"
    assert out["extra_body"]["google"]["thinking_config"]["include_thoughts"] is True

def test_gemini_via_aggregator_gateway_keeps_original_shape(transport, mod, monkeypatch):
    """聚合网关承载的 gemini 模型不得注入 google 扩展字段。

    实测 OpenCode Go（opencode.ai/zen/go/v1）对顶层 google 直接 400：
    "google: cannot be represented by google; use scoped provider_options"。
    该路径必须保持改动前的请求形状（含 thinking_budget / thinking 原样）。
    """
    monkeypatch.setattr(mod, "resolve_model_capabilities", lambda cfg: {"thinking_param": "thinking_budget"})
    monkeypatch.setattr(mod, "get_provider_profile", lambda cfg: {"family": "gemini"})
    out = transport.build_request_kwargs(
        {
            "API_URL": "https://opencode.ai/zen/go/v1",
            "模型名称": "gemini-4-argon",
            "思考模式": True,
            "思考预算": 8192,
        }
    )
    assert "google" not in out["extra_body"]
    # 网关路径保持原行为：预算型仍按 t_param 发 thinking_budget
    assert out["extra_body"]["thinking_budget"] == 8192

def test_non_gemini_never_requests_thought_summaries(transport, mod, monkeypatch):
    """非 Gemini 家族不得被注入 google.thinking_config"""
    monkeypatch.setattr(
        mod,
        "resolve_model_capabilities",
        lambda cfg: {"thinking_param": "reasoning_effort", "reasoning_effort_values": ["low", "medium", "high"]},
    )
    monkeypatch.setattr(mod, "get_provider_profile", lambda cfg: {"family": "openai"})
    out = transport.build_request_kwargs({"模型名称": "gpt-6.1-sol", "思考模式": True, "思考等级": "high"})
    assert "google" not in out["extra_body"]


# ---------- 6. finish_reason=None 不发 finish ----------


def test_no_finish_when_none(transport):
    events = list(transport.to_events([_chunk(content="x")]))
    assert not [e for e in events if e.type == "finish"]


# ---------- 7. 空 delta 不产事件 ----------


def test_empty_delta_no_events(transport):
    assert list(transport.to_events([_chunk()])) == []


# ---------- 8. 同一 chunk 含 content 与 tool_calls ----------


def test_content_and_tool_calls_in_same_chunk(transport):
    events = list(
        transport.to_events([_chunk(content="先说明", tool_calls=[_tc(tc_id="c9", name="go", arguments="{}")])])
    )
    types = [e.type for e in events]
    assert types == ["content_delta", "tool_call_begin", "tool_args_delta"]


# ---------- 9. usage 附在普通 chunk ----------


def test_usage_on_normal_chunk(transport):
    usage = SimpleNamespace(prompt_tokens=5, completion_tokens=0, total_tokens=5)
    events = list(transport.to_events([_chunk(content="a", usage=usage)]))
    assert [e.type for e in events] == ["content_delta", "usage"]


# ---------- 10. 错误映射 ----------


def test_classify_error_tool_order(transport):
    assert transport.classify_error("Error code: 400 - 2013 tool call result does not follow tool call") == "tool_order"
    assert transport.classify_error("tool_calls cannot be empty") is None


def test_classify_error_missing_args(transport):
    assert transport.classify_error("Missing required arguments: path") == "missing_args"
    assert transport.classify_error("missing a required argument: query") == "missing_args"
    assert transport.classify_error("rate limit exceeded") is None


# ---------- 11. 请求组装 ----------


def test_build_request_kwargs_basic(transport, monkeypatch):
    monkeypatch.setattr(transport, "_apply_thinking", lambda *a: None)  # 隔离思考映射（另有测试）
    out = transport.build_request_kwargs(
        {"模型名称": "gpt-4o", "API_KEY": "sk-x", "API_URL": "https://x", "最大输出": 100}
    )
    assert out["model"] == "gpt-4o"
    assert out["extra_body"]["max_tokens"] == 100
    # 认证头不在组装结果内（由 worker 统一算后经 create_stream 注入）
    assert "_auth_headers" not in out


def test_sampling_params_go_top_level(transport, monkeypatch):
    """温度/top_p 不进 extra_body，改走 SDK 顶层参数（修复：曾因 skip_params 静默丢弃，
    用户配置在主对话从不生效，与 subagent_worker 行为分嵐）"""
    monkeypatch.setattr(transport, "_apply_thinking", lambda *a: None)
    out = transport.build_request_kwargs({"模型名称": "gpt-4o", "温度": 0.5, "top_p": 0.9})
    assert "temperature" not in out["extra_body"]
    assert "top_p" not in out["extra_body"]
    # 顶层注入：与 subagent_worker 对齐，用户采样配置真正生效（create_stream 内 req_kwargs.update 展开）
    assert out["top_level"]["temperature"] == 0.5
    assert out["top_level"]["top_p"] == 0.9


def test_penalty_params_go_top_level(transport, monkeypatch):
    """presence_penalty / frequency_penalty 同走顶层（同属 _SAMPLING_PARAMS 闭集）"""
    monkeypatch.setattr(transport, "_apply_thinking", lambda *a: None)
    out = transport.build_request_kwargs({"模型名称": "gpt-4o", "presence_penalty": 0.3, "frequency_penalty": 0.7})
    assert "presence_penalty" not in out["extra_body"]
    assert "frequency_penalty" not in out["extra_body"]
    assert out["top_level"]["presence_penalty"] == 0.3
    assert out["top_level"]["frequency_penalty"] == 0.7


def test_provider_declared_unsupported_params_dropped(transport, mod, monkeypatch):
    """服务商声明 unsupported_params：命中字段整条剔除（Gemini 原生无 penalty 概念）。

    黑名单来自 providers 插件 capabilities，transport 只做通用过滤，不按 provider 硬编码。
    """
    monkeypatch.setattr(transport, "_apply_thinking", lambda *a: None)
    monkeypatch.setattr(
        mod,
        "get_provider_profile",
        lambda cfg: {"family": "gemini", "unsupported_params": ["frequency_penalty", "presence_penalty"]},
    )
    out = transport.build_request_kwargs(
        {
            "模型名称": "gemini-4-hydrogen",
            "presence_penalty": 0.3,
            "frequency_penalty": 0.7,
            "温度": 0.5,
        }
    )
    assert "presence_penalty" not in out["top_level"]
    assert "frequency_penalty" not in out["top_level"]
    assert "presence_penalty" not in out["extra_body"]
    assert out["top_level"]["temperature"] == 0.5  # 未命中黑名单的参数不受影响

def test_no_unsupported_params_declaration_keeps_penalties(transport, mod, monkeypatch):
    """服务商未声明黑名单（OpenAI 系）：penalty 参数照旧走顶层，不得误伤。"""
    monkeypatch.setattr(transport, "_apply_thinking", lambda *a: None)
    monkeypatch.setattr(mod, "get_provider_profile", lambda cfg: {"family": "openai"})
    out = transport.build_request_kwargs({"模型名称": "gpt-4o", "frequency_penalty": 0.7})
    assert out["top_level"]["frequency_penalty"] == 0.7

def test_build_request_kwargs_o1_skips_sampling(transport, monkeypatch):
    monkeypatch.setattr(transport, "_apply_thinking", lambda *a: None)
    out = transport.build_request_kwargs({"模型名称": "o1-preview", "温度": 0.5, "top_p": 0.9})
    assert "temperature" not in out["extra_body"] and "top_p" not in out["extra_body"]
    # o1/o3 顶层也丢弃（chat/completions 不接受采样参数）
    assert "temperature" not in out
    assert "top_p" not in out


def test_build_request_kwargs_bce_auth_not_in_transport(transport, monkeypatch):
    """认证头组装归 worker（_build_auth_headers 唯一组装点），transport 不再自算"""
    monkeypatch.setattr(transport, "_apply_thinking", lambda *a: None)
    out = transport.build_request_kwargs({"模型名称": "ernie", "API_KEY": "ak", "认证方式": "bce"})
    assert "_auth_headers" not in out


def test_build_request_kwargs_caps_max_tokens(transport, monkeypatch):
    monkeypatch.setattr(transport, "_apply_thinking", lambda *a: None)
    out = transport.build_request_kwargs({"模型名称": "m", "最大输出": 999999}, cap_max_tokens=lambda m, r: 8192)
    assert out["extra_body"]["max_tokens"] == 8192

# ---------- 11b. gpt-5+ / o 系参数形态（P1-22） ----------

def test_gpt6_uses_max_completion_tokens(transport, monkeypatch):
    """gpt-5 起 chat/completions 弃用 max_tokens，只认 max_completion_tokens。"""
    monkeypatch.setattr(transport, "_apply_thinking", lambda *a: None)
    out = transport.build_request_kwargs({"模型名称": "gpt-6.1-sol", "最大输出": 4096})
    assert out["extra_body"]["max_completion_tokens"] == 4096
    assert "max_tokens" not in out["extra_body"]

def test_gpt6_drops_sampling_but_keeps_penalties(transport, monkeypatch):
    """推理模型拒绝 temperature / top_p，但受理 presence / frequency_penalty。"""
    monkeypatch.setattr(transport, "_apply_thinking", lambda *a: None)
    out = transport.build_request_kwargs(
        {
            "模型名称": "gpt-6.1-sol",
            "温度": 0.7,
            "top_p": 1.0,
            "presence_penalty": 0.1,
            "frequency_penalty": 0.2,
        }
    )
    assert "temperature" not in out["top_level"]
    assert "top_p" not in out["top_level"]
    assert out["top_level"]["presence_penalty"] == 0.1
    assert out["top_level"]["frequency_penalty"] == 0.2

def test_gpt4_keeps_legacy_params(transport, monkeypatch):
    """旧模型形态不变：仍发 max_tokens 且保留采样参数（回归护栏）。"""
    monkeypatch.setattr(transport, "_apply_thinking", lambda *a: None)
    out = transport.build_request_kwargs({"模型名称": "gpt-4o", "最大输出": 100, "温度": 0.7, "top_p": 0.9})
    assert out["extra_body"]["max_tokens"] == 100
    assert "max_completion_tokens" not in out["extra_body"]
    assert out["top_level"]["temperature"] == 0.7
    assert out["top_level"]["top_p"] == 0.9

def test_gpt6_reasoning_effort_falls_back_to_valid_value(transport, monkeypatch):
    """中转站私有 ID 无 models.dev 档位数据，用户存的 max 要收敛到合法档位。"""
    monkeypatch.setattr("plugins.conversation_engine.core.modelmeta.model_capabilities._get_dynamic_model_capabilities", lambda name: None)
    out = transport.build_request_kwargs(
        {
            "模型名称": "gpt-6.1-sol",
            "思考模式": True,
            "思考等级": "max",
            "声明_思考参数": "reasoning_effort",
        }
    )
    assert out["extra_body"]["reasoning_effort"] in {"low", "medium", "high", "xhigh"}

def test_gpt6_invalid_effort_never_emits_max(transport, monkeypatch):
    """缺少档位声明的中转站拒收 minimal / max。模拟未收录模型，避免依赖本机同步结果。"""
    monkeypatch.setattr("plugins.conversation_engine.core.modelmeta.model_capabilities._get_dynamic_model_capabilities", lambda name: None)
    for effort in ("minimal", "max", "ultra", ""):
        out = transport.build_request_kwargs(
            {
                "模型名称": "gpt-6.1-sol",
                "思考模式": True,
                "思考等级": effort,
                "声明_思考参数": "reasoning_effort",
            }
        )
        assert out["extra_body"].get("reasoning_effort") in {"low", "medium", "high", "xhigh"}


# ---------- 12. 能力声明与契约 ----------


def test_transport_satisfies_contract(transport):
    from plugins.conversation_engine.contracts.protocol_transport import ProtocolTransport

    assert isinstance(transport, ProtocolTransport)
    assert transport.id == "openai_chat"
    assert transport.supports_streaming is True


# ---------- 13. token 上限钳制注入（回归：漏注导致 400 错误码 1210） ----------


def test_cap_max_tokens_injected_applies_to_request(transport):
    """回归：worker 逐请求传入 cap_max_tokens，否则用户配的极大值直接透传被上游拒。

    实况：MiniMax 限制 max_tokens ∈ [1, 131072]，用户配 200000 → 400 code 1210。
    """
    out = transport.build_request_kwargs(
        {"模型名称": "MiniMax-M2", "最大输出": 200000},
        cap_max_tokens=lambda model, req: min(int(req), 65536),
    )
    assert out["extra_body"]["max_tokens"] == 65536


def test_cap_max_tokens_none_passes_through(transport):
    """未注入时不钳制（独立使用场景；worker 路径必须注入）"""
    out = transport.build_request_kwargs(
        {"模型名称": "m", "最大输出": 200000}, cap_max_tokens=transport._cap_max_tokens
    )
    assert out["extra_body"]["max_tokens"] == 200000


def test_empty_max_output_is_not_sent(transport):
    """空串「最大输出」不得进请求体，否则网关 422（max_tokens 期望整数收到 ""）。

    模型参数页曾以空串落盘；传输器用 `is not None` 放行空串，钳制函数
    int("") 抛异常后原样透传，最终发出 max_tokens: "" 被上游拒。
    """
    out = transport.build_request_kwargs({"模型名称": "gpt-4o", "最大输出": ""})
    assert "max_tokens" not in out["extra_body"]
    assert "max_completion_tokens" not in out["extra_body"]


# ---------- 14. 模型级流式能力声明（worker 消费，替代模型名硬编码） ----------


def test_supports_streaming_for_o1_family_returns_false(transport):
    """o1/o3 的 chat/completions 不接受 stream 参数 → 声明 False"""
    assert transport.supports_streaming_for({"模型名称": "o1-preview"}) is False
    assert transport.supports_streaming_for({"模型名称": "o3-mini"}) is False


def test_supports_streaming_for_normal_models_returns_true(transport):
    assert transport.supports_streaming_for({"模型名称": "gpt-4o"}) is True
    assert transport.supports_streaming_for({"模型名称": "gpt-5.2"}) is True
    assert transport.supports_streaming_for({}) is True


def test_create_stream_uses_model_level_streaming_flag(transport, monkeypatch):
    """create_stream 的 stream 参数随模型变（o1 场景 False）"""
    captured = {}

    class _Completions:
        @staticmethod
        def create(**kwargs):
            captured.update(kwargs)
            return iter(())

    class _Chat:
        completions = _Completions()

    class _Client:
        chat = _Chat()

    transport.create_stream({"模型名称": "o1-preview"}, [{"role": "user", "content": "x"}], client=_Client())
    assert captured["stream"] is False
    transport.create_stream({"模型名称": "gpt-4o"}, [{"role": "user", "content": "x"}], client=_Client())
    assert captured["stream"] is True

def test_create_stream_headers_timeout_only_for_streaming(transport):
    """流式请求带等响应头读超时（180s），非流式保持 client 默认 600s"""
    captured = []

    class _Completions:
        @staticmethod
        def create(**kwargs):
            captured.append(kwargs)
            return iter(())

    class _Chat:
        completions = _Completions()

    class _Client:
        chat = _Chat()

    transport.create_stream({"模型名称": "gpt-4o"}, [{"role": "user", "content": "x"}], client=_Client())
    transport.create_stream({"模型名称": "o1-preview"}, [{"role": "user", "content": "x"}], client=_Client())
    assert captured[0]["timeout"].read == 180.0
    assert captured[0]["timeout"].connect == 60.0
    assert "timeout" not in captured[1]


# ---------- 9. 非流式 ChatCompletion 归一（o1/o3 stream=False） ----------


def _completion(content=None, tool_calls=None, reasoning=None):
    """stream=False 时 SDK 返回的单对象形状（choices[0].message 携带最终态）"""
    message = SimpleNamespace(content=content, tool_calls=tool_calls, reasoning_content=reasoning)
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=None)


def test_non_stream_completion_yields_content_only(transport):
    """非流式单对象 → content_delta；不发 usage/finish（sink 非流式分支负责记账）"""
    events = list(transport.to_events(_completion(content="你好")))
    assert [(e.type, e.text) for e in events] == [("content_delta", "你好")]


def test_non_stream_completion_reasoning_before_content(transport):
    """思考先于正文 emit，保持 UI 思考块在前"""
    events = list(transport.to_events(_completion(content="答", reasoning="想")))
    assert [e.type for e in events] == ["reasoning_delta", "content_delta"]


def test_non_stream_completion_tool_calls_normalized_as_begin_args_pair(transport):
    """tool_call 归一为 begin+args_delta 对（sink 按 begin 建 buffer，args 走既有解析路径）"""
    tc = SimpleNamespace(
        index=0, id="call_1", function=SimpleNamespace(name="read", arguments='{"p":1}'), thought_signature="sig"
    )
    events = list(transport.to_events(_completion(tool_calls=[tc])))
    assert [(e.type, e.tool_call_id, e.name, e.text) for e in events] == [
        ("tool_call_begin", "call_1", "read", ""),
        ("tool_args_delta", "call_1", "read", '{"p":1}'),
    ]
    assert events[0].thought_signature == "sig"


def test_non_stream_completion_missing_id_falls_back_to_index(transport):
    tc = SimpleNamespace(index=2, id="", function=SimpleNamespace(name="ls", arguments="{}"), thought_signature="")
    events = list(transport.to_events(_completion(tool_calls=[tc])))
    assert events and all(e.tool_call_id == "index_2" for e in events)


def test_non_stream_completion_unnamed_tool_call_skipped(transport):
    """无名的完整调用无法建 buffer（与流式孤立 delta 同规则），跳过"""
    tc = SimpleNamespace(index=0, id="call_x", function=SimpleNamespace(name="", arguments="{}"), thought_signature="")
    assert list(transport.to_events(_completion(tool_calls=[tc]))) == []


def test_non_stream_completion_empty_choices_yields_no_events(transport):
    """空响应 → 空事件流，交给 sink 的非流式 usage 分支与空响应检测兜底"""
    assert list(transport.to_events(SimpleNamespace(choices=[]))) == []


def test_non_stream_end_to_end_via_create_stream(transport):
    """端到端：o1 配置 → create(stream=False) 返回单对象 → 归一为 content 事件"""

    class _Completions:
        @staticmethod
        def create(**kwargs):
            assert kwargs["stream"] is False
            return _completion(content="非流式回复")

    class _Chat:
        completions = _Completions()

    class _Client:
        chat = _Chat()

    stream = transport.create_stream({"模型名称": "o1-preview"}, [{"role": "user", "content": "x"}], client=_Client())
    events = list(stream)
    assert [e.type for e in events] == ["content_delta"]


# ---------- 15. 并发隔离（回归：transport 共享单例被多 worker 互相覆盖） ----------


def test_per_request_client_never_touches_shared_instance(transport):
    """per-request 入参不落实例：连续两次不同 client 调用后，实例仍时不持有任何 client。

    历史缺陷：worker 调 set_client_factory 把本 worker 的 client 写进共享单例，
    并发 worker 互相覆盖 → 请求编程到别家服务商端点（MiniMax 端点收到 glm-5.3-flash）。
    """
    used = []

    def _make_client(tag):
        class _Completions:
            @staticmethod
            def create(**kwargs):
                used.append(tag)
                return iter(())

        class _Chat:
            completions = _Completions()

        class _Client:
            chat = _Chat()

        return _Client()

    transport.create_stream({"模型名称": "m-a"}, [], client=_make_client("A"))
    transport.create_stream({"模型名称": "m-b"}, [], client=_make_client("B"))
    assert used == ["A", "B"]
    # 关键断言：实例上不得沉淀 client 或钳制函数
    assert transport._client_factory is None
    assert transport._cap_max_tokens is None


def test_concurrent_requests_keep_own_client(transport):
    """并发：多线程各传自己的 client，出发的请求必须命中自己的（不被其他线程抢走）。

    模拟原缺陷：set_client_factory 方式下 A 写完 B 写，A 的请求会用 B 的 client。
    """
    import threading

    N = 8
    barrier = threading.Barrier(N)
    seen = {}
    errors = []

    def _client_for(name):
        class _Completions:
            @staticmethod
            def create(**kwargs):
                # 请求发出时回读当前线程持有的名字
                seen.setdefault(name, set()).add(kwargs.get("model"))
                return iter(())

        class _Chat:
            completions = _Completions()

        class _Client:
            chat = _Chat()

        return _Client()

    def _worker(idx):
        name = f"w{idx}"
        try:
            barrier.wait(timeout=5)
            transport.create_stream({"模型名称": name}, [], client=_client_for(name))
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(N)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=10)

    assert not errors, errors
    # 每个 worker 的 client 只应发出自己的模型名
    for i in range(N):
        assert seen.get(f"w{i}") == {f"w{i}"}, seen


# ---------- N. capability_type 内存态键不得经通配分支直发网关 ----------


def test_capability_type_not_leaked_into_extra_body(transport):
    """capability_type 是 Task 4 派生的内存态配置元数据，严禁进请求体（server_id 同款坑）。"""
    result = transport.build_request_kwargs(
        {
            "模型名称": "gpt-4o",
            "API_URL": "https://x/v1",
            "API_KEY": "sk",
            "capability_type": "chat",
            "display_name": "示例",
        }
    )
    assert result["model"] == "gpt-4o"
    assert "capability_type" not in result["extra_body"]
    assert "capability_type" not in result["top_level"]


@pytest.mark.parametrize(
    "fields,expected",
    [
        ({"prompt_cache_hit_tokens": 9000}, 9000),
        ({"cached_tokens": 7200}, 7200),
        ({"cache_read_input_tokens": 4500}, 4500),
        ({"prompt_tokens_details": {"cached_tokens": 1234}}, 1234),
        ({"prompt_tokens_details": SimpleNamespace(cached_tokens=None), "prompt_cache_hit_tokens": 9000}, 9000),
        ({"prompt_tokens_details": SimpleNamespace(cached_tokens=0), "prompt_cache_hit_tokens": 9000}, 0),
        ({"prompt_tokens_details": SimpleNamespace(cached_tokens=None)}, None),
        ({"prompt_cache_hit_tokens": "N/A"}, None),
        ({}, None),
    ],
)
def test_cache_stream_and_non_stream_agree(transport, fields, expected):
    from plugins.conversation_engine.core.workers.cache_tracker import CacheHitRateTracker
    from plugins.conversation_engine.core.workers.model_exchange import _build_token_usage

    original = SimpleNamespace(prompt_tokens=10000, completion_tokens=40, total_tokens=10040, **fields)
    event = transport._usage_event(original)
    for source in (original, event.usage, vars(original)):
        tracker = CacheHitRateTracker()
        stats = tracker.record_usage(source)
        assert stats.cache_read_tokens == (expected or 0)
        assert stats.cache_reported == (expected is not None)
        assert _build_token_usage(event.usage, stats)["cache_reported"] == (expected is not None)
        assert tracker.get_session_stats().cache_misses == int(expected == 0)
        tracker.record_usage_dict({"prompt_tokens": 10000, "prompt_tokens_details": {"cached_tokens": 5000}})
        assert tracker.get_current_hit_rate() == pytest.approx(
            (5000 + (expected or 0)) / (10000 if expected is None else 20000)
        )
