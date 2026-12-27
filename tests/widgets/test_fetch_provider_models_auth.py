# -*- coding: utf-8 -*-
"""模型列表发现（discovery）回归测试，对齐 codefox 的三种 discovery style。

修复背景：
- 内置 fetch_provider_models 只在 auth_type=bearer 时带 Authorization，auth_type
  =anthropic 时一个鉴权头都不发 → /v1/models 必 401。Kimi For Coding / MiniMax
  (Anthropic) / MiniMax (International) 没有 models_hook，导致「获取模型列表」与
  自动刷新模型全部失败。
- Anthropic 端点惯例 base 不含 /v1：模型列表路径要补 /v1/models，并带
  x-api-key + anthropic-version（codefox anthropic_models 同款，limit 放大到 1000）。
- Google Gemini 的 OpenAI 兼容端点不提供 GET /models（实测 404），改走插件
  models_hook 调原生 /v1beta/models?key=。
"""

import importlib.util
from pathlib import Path

_PROVIDERS_DIR = (
    Path(__file__).resolve().parents[2] / "plugins" / "system-providers" / "providers"
)


class _Resp:
    def __init__(self, status_code=200, data=None):
        self.status_code = status_code
        self._data = data or {}
        self.text = ""

    def json(self):
        return self._data


def _load_plugin(name):
    path = _PROVIDERS_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_test_plugin_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Registry:
    def __init__(self):
        self.items = {}

    def register(self, provider, source=""):
        self.items[provider.name] = provider


def test_anthropic_auth_sends_x_api_key_and_version(monkeypatch):
    """anthropic 认证：带 x-api-key + anthropic-version（+limit），不再空头请求"""
    from plugins.qt_frontend.widgets.cards.settings import provider_edit_card as pec

    calls = []

    def fake_get(url, headers=None, timeout=None, params=None):
        calls.append({"url": url, "headers": dict(headers or {}), "params": dict(params or {})})
        return _Resp(200, {"data": [{"id": "k3.1-pro"}, {"id": "text-embedding-model"}]})

    monkeypatch.setattr(pec.requests, "get", fake_get)
    kept, removed, status = pec.fetch_provider_models(
        "https://api.kimi.com/coding/v1", "sk-kimi", "Kimi For Coding", "anthropic", "chat"
    )
    assert status == "ok"
    assert kept == ["k3.1-pro"]
    assert removed == ["text-embedding-model"]
    assert calls[0]["url"] == "https://api.kimi.com/coding/v1/models"
    assert calls[0]["headers"]["x-api-key"] == "sk-kimi"
    assert calls[0]["headers"]["anthropic-version"] == "2023-06-01"
    assert calls[0]["params"]["limit"] == 1000


def test_anthropic_auth_prefers_v1_models_when_base_without_v1(monkeypatch):
    """base 不含 /v1 的 anthropic 端点：先试 /v1/models，再退回 /models"""
    from plugins.qt_frontend.widgets.cards.settings import provider_edit_card as pec

    calls = []

    def fake_get(url, headers=None, timeout=None, params=None):
        calls.append(url)
        if url.endswith("/v1/models"):
            return _Resp(200, {"data": [{"id": "claude-x"}]})
        return _Resp(404, {})

    monkeypatch.setattr(pec.requests, "get", fake_get)
    kept, removed, status = pec.fetch_provider_models(
        "https://api.anthropic.com", "sk-ant", "Anthropic", "anthropic", "chat"
    )
    assert status == "ok"
    assert kept == ["claude-x"]
    assert calls == ["https://api.anthropic.com/v1/models"]


def test_bearer_auth_keeps_authorization_and_url_order(monkeypatch):
    """bearer 既有行为不变：Authorization 头 + /models 优先"""
    from plugins.qt_frontend.widgets.cards.settings import provider_edit_card as pec

    calls = []

    def fake_get(url, headers=None, timeout=None, params=None):
        calls.append({"url": url, "headers": dict(headers or {}), "params": params})
        return _Resp(200, {"data": [{"id": "llama-x"}]})

    monkeypatch.setattr(pec.requests, "get", fake_get)
    kept, _removed, status = pec.fetch_provider_models(
        "https://api.groq.com/openai/v1", "sk-groq", "Groq", "bearer", "chat"
    )
    assert status == "ok"
    assert kept == ["llama-x"]
    assert calls[0]["url"] == "https://api.groq.com/openai/v1/models"
    assert calls[0]["headers"] == {"Authorization": "Bearer sk-groq"}
    assert calls[0]["params"] is None


def test_gemini_models_hook_uses_native_models_endpoint(monkeypatch):
    """Gemini 模型发现走原生 /v1beta/models?key=（OpenAI 兼容端点 /models 404）"""
    import requests

    plugin = _load_plugin("gemini")
    calls = []

    def fake_get(url, params=None, timeout=None, headers=None):
        calls.append({"url": url, "params": dict(params or {})})
        return _Resp(
            200,
            {
                "models": [
                    {
                        "name": "models/gemini-2.5-pro",
                        "supportedGenerationMethods": ["generateContent", "countTokens"],
                    },
                    {
                        "name": "models/text-embedding-004",
                        "supportedGenerationMethods": ["embedContent"],
                    },
                ]
            },
        )

    monkeypatch.setattr(requests, "get", fake_get)
    cfg = {"API_URL": "https://generativelanguage.googleapis.com/v1beta/openai/", "API_KEY": "AIza-x"}
    assert plugin._fetch_models(cfg) == ["gemini-2.5-pro"]
    assert calls[0]["url"] == "https://generativelanguage.googleapis.com/v1beta/models"
    assert calls[0]["params"]["key"] == "AIza-x"
    assert calls[0]["params"]["pageSize"] == 1000

    # 置空 key 不请求
    assert plugin._fetch_models({"API_URL": cfg["API_URL"], "API_KEY": " "}) == []


def test_gemini_registers_models_hook():
    plugin = _load_plugin("gemini")
    reg = _Registry()
    plugin.register(reg)
    p = reg.items["Google Gemini"]
    assert p.capabilities.get("models_hook") is plugin._fetch_models
    assert p.models_dev_id == "google"


def test_volcengine_models_no_surrounding_whitespace_and_copilot_models_dev_id():
    """数据卫生：火山模型名无首尾空格；火山/Copilot 补齐 models.dev 映射"""
    volc = _load_plugin("volcengine")
    reg = _Registry()
    volc.register(reg)
    p = reg.items["火山方舟"]
    assert all(m == m.strip() for m in p.models)
    assert p.models_dev_id == "volcengine-coding-plan"

    copilot = _load_plugin("github_copilot")
    reg2 = _Registry()
    copilot.register(reg2)
    assert reg2.items["GitHub Copilot"].models_dev_id == "github-copilot"
