# -*- coding: utf-8 -*-
"""OpenAI Codex (OAuth) Responses 请求契约回归测试。

背景（2026-12-25 真实 ChatGPT 订阅后端实测）：
1. POST https://chatgpt.com/backend-api/codex/responses 强制要求 store=False，
   缺省时报 400 {"detail": "Store must be set to false"}。
2. Codex 系列模型 reasoning.effort 不接受 "none"（支持 low/medium/high/xhigh/max），
   传 "none" 报 400 unsupported_value；关闭思考时须降级为最低档 "low"。
3. 内置列表里的 gpt-5.3-codex / gpt-5.2 等旧默认型号已被该 ChatGPT 账号目录下线。

约束：这些覆盖只作用于 Codex backend，通用 /responses（OpenAI 官方、DeepSeek、
中转网关）不得被降级（如通用 API 的 effort="none" 与原样省略 store 保持不变）。
"""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parent.parent.parent
_PROVIDERS = _ROOT / "plugins" / "system-providers" / "providers"
_ADAPTERS = _ROOT / "plugins" / "system-model-adapters" / "model_adapters"
_TRANSPORT = _ROOT / "plugins" / "system-transports" / "transports" / "openai_responses.py"


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def transport():
    return _load(_TRANSPORT, "openai_responses_codex_fix_test").OpenAIResponsesTransport()


@pytest.fixture(scope="module")
def codex_adapter():
    return _load(_ADAPTERS / "codex_oauth_family.py", "codex_adapter_fix_test").CodexOAuthFamilyAdapter()


@pytest.fixture(scope="module")
def codex_provider():
    return _load(_PROVIDERS / "openai_codex_oauth.py", "openai_codex_oauth_fix_test")


def test_codex_adapter_flags_declare_codex_backend(codex_adapter):
    for cfg in (
        {"provider_name": "OpenAI Codex (OAuth)"},
        {"API_URL": "https://chatgpt.com/backend-api/codex"},
    ):
        flags = codex_adapter.protocol_flags(cfg)
        assert flags.protocol == "responses"
        assert flags.use_responses_api is True
        assert (flags.extra or {}).get("codex_backend") is True


def test_codex_transport_sets_store_false_and_safe_no_thinking(transport, codex_adapter):
    # 经 build_request_kwargs 直接调用时（无完整 create_stream 上下文）
    # 也必须根据 provider_name / API_URL 识别 Codex backend
    cfg = {
        "provider_name": "OpenAI Codex (OAuth)",
        "API_URL": "https://chatgpt.com/backend-api/codex",
        "模型名称": "gpt-6.2-sol",
        "思考模式": False,
    }
    kwargs = transport.build_request_kwargs(
        cfg, [{"type": "message"}], None, None, None
    )
    assert kwargs["store"] is False
    assert kwargs["reasoning"] == {"effort": "low"}


def test_codex_transport_thinking_on_keeps_summary(transport):
    cfg = {
        "provider_name": "OpenAI Codex (OAuth)",
        "API_URL": "https://chatgpt.com/backend-api/codex",
        "模型名称": "gpt-6.2-sol",
        "思考模式": True,
        "思考等级": "max",
    }
    kwargs = transport.build_request_kwargs(cfg, [], None, None, None)
    assert kwargs["store"] is False
    assert kwargs["reasoning"] == {"effort": "max", "summary": "auto"}


def test_codex_by_provider_name_without_api_url_or_registry(transport, monkeypatch):
    """不传 API_URL 且 adapter 注册表未初始化时，按 provider_name 仍能识别 Codex backend"""
    from plugins.conversation_engine.registries.model_adapter_registry import ModelAdapterRegistry

    empty_reg = ModelAdapterRegistry()
    monkeypatch.setattr(ModelAdapterRegistry, "get_instance", staticmethod(lambda: empty_reg))
    cfg = {"provider_name": "OpenAI Codex (OAuth)", "模型名称": "gpt-6.1-sol"}
    kwargs = transport.build_request_kwargs(cfg, [], None, None, None)
    assert kwargs["store"] is False


def test_generic_openai_responses_unaffected(transport):
    cfg = {
        "provider_name": "OpenAI",
        "API_URL": "https://api.openai.com/v1",
        "模型名称": "gpt-5",
        "思考模式": False,
    }
    kwargs = transport.build_request_kwargs(cfg, [], None, None, None)
    assert "store" not in kwargs
    assert kwargs["reasoning"] == {"effort": "none"}


def test_create_stream_applies_store_false_via_process_flags(transport, codex_adapter):
    from plugins.conversation_engine.registries.model_adapter_registry import ModelAdapterRegistry

    captured = {}

    class _FakeResponses:
        def create(self, **kwargs):
            captured.update(kwargs)
            return iter(())

    registry = ModelAdapterRegistry.get_instance()
    registry.register(codex_adapter, source="test-codex-store-fix")
    try:
        transport.create_stream(
            {
                "provider_name": "OpenAI Codex (OAuth)",
                "API_URL": "https://chatgpt.com/backend-api/codex",
                "模型名称": "gpt-6.2-sol",
                "思考模式": False,
            },
            [{"role": "user", "content": "hi"}],
            client=SimpleNamespace(responses=_FakeResponses()),
        )
    finally:
        registry.unregister_source("test-codex-store-fix")
    assert captured["store"] is False
    assert captured["reasoning"] == {"effort": "low"}


def test_provider_default_models_are_retired_free(codex_provider):
    captured = []

    class _Reg:
        def register(self, p):
            captured.append(p)

    codex_provider.register(_Reg())
    p = captured[0]
    assert p.default_model == "gpt-6.2-sol"
    assert p.models == ["gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.3-astra"]
    for legacy in ("gpt-5.3-codex", "gpt-5.2", "gpt-5.4", "gpt-5.5"):
        assert legacy not in p.models
