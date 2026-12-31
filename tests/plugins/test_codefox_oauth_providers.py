# -*- coding: utf-8 -*-
"""codefox 适配的 5 家 OAuth 服务商插件：注册隔离 / 动态头 / 登录 / 适配器。

覆盖 Anthropic、OpenRouter、xAI、Kimi For Coding、OpenAI Codex 的 OAuth 版。
全部用 monkeypatch 打桩网络与磁盘缓存，不发真实请求、不写真实 app.config。
"""

import base64
import importlib.util
import json
import time
from pathlib import Path

import pytest

_PROVIDERS_DIR = (
    Path(__file__).resolve().parents[2]
    / "plugins"
    / "system-providers"
    / "providers"
)
_ADAPTERS_DIR = (
    Path(__file__).resolve().parents[2]
    / "plugins"
    / "system-model-adapters"
    / "model_adapters"
)

_FILES = [
    ("anthropic_oauth", "Anthropic (OAuth)", "https://api.anthropic.com", "anthropic", "anthropic_oauth"),
    ("openrouter_oauth", "OpenRouter (OAuth)", "https://openrouter.ai/api/v1", "bearer", "openrouter_oauth"),
    ("xai_oauth", "xAI (OAuth)", "https://api.x.ai/v1", "bearer", "xai_oauth"),
    ("kimi_coding_oauth", "Kimi For Coding (OAuth)", "https://api.kimi.com/coding/v1", "anthropic", "kimi_coding_oauth"),
    ("openai_codex_oauth", "OpenAI Codex (OAuth)", "https://chatgpt.com/backend-api/codex", "bearer", "openai_codex_oauth"),
]


def _load(name):
    path = _PROVIDERS_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_test_codefox_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Registry:
    """最小注册表桩：只收集 ProviderDef。"""

    def __init__(self):
        self.items = {}

    def register(self, provider, source=""):
        self.items[provider.name] = provider


def _pin_cache(plugin, tmp_path):
    """把共享 OAuth 工具的凭据缓存重定向到 tmp_path，避免写真实 app_data 目录。"""
    oa = plugin._shared()
    directory = tmp_path / "cache"
    directory.mkdir(parents=True, exist_ok=True)
    oa.cache_dir = lambda name: directory  # noqa: E731
    return oa


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _fake_jwt(account_id: str) -> str:
    header = _b64url(json.dumps({"alg": "none"}).encode())
    payload = _b64url(json.dumps({"https://api.openai.com/auth": {"chatgpt_account_id": account_id}}).encode())
    return f"{header}.{payload}.sig"


# ── 注册与隔离 ──────────────────────────────────────────────────


def test_five_oauth_providers_registered_with_independent_family():
    for fname, name, api_url, auth_type, family in _FILES:
        plugin = _load(fname)
        reg = _Registry()
        plugin.register(reg)
        assert set(reg.items) == {name}
        p = reg.items[name]
        assert p.api_url == api_url
        assert p.auth_type == auth_type
        assert p.family == family
        caps = p.capabilities
        assert callable(caps["login_hook"])
        assert callable(caps["models_hook"])
        assert "list_group" not in caps  # 显式声明会压掉 OAuth 自动分组


def test_oauth_providers_grouped_as_oauth(monkeypatch):
    from plugins.model_backend.registries.provider_registry import ProviderRegistry
    from plugins.qt_frontend.widgets.cards.settings.provider_setting_card import _group_of

    live = ProviderRegistry()
    for fname, *_ in _FILES:
        _load(fname).register(live)
    monkeypatch.setattr(ProviderRegistry, "get_instance", staticmethod(lambda: live))
    for _, name, *_ in _FILES:
        assert _group_of(name, {}) == "OAuth", name


# ── 动态头 ─────────────────────────────────────────────────────


def test_anthropic_extra_headers_override_both_credentials(tmp_path):
    plugin = _load("anthropic_oauth")
    oa = _pin_cache(plugin, tmp_path)
    oa.cache_put("anthropic", "rt-1", access_token="at-1", refresh_token="rt-1", expires_at=time.time() + 3600)
    cfg = {"API_KEY": "rt-1"}
    extra = plugin._EXTRA_HEADERS
    assert extra["Authorization"](cfg) == "Bearer at-1"
    assert extra["x-api-key"](cfg) == "at-1"
    assert "oauth-2025-04-20" in extra["anthropic-beta"]
    assert extra["user-agent"].startswith("claude-cli/")


def test_kimi_and_xai_use_access_token_from_cache(tmp_path):
    for fname, cache_name in (("kimi_coding_oauth", "kimi_coding"), ("xai_oauth", "xai")):
        plugin = _load(fname)
        oa = _pin_cache(plugin, tmp_path)
        oa.cache_put(cache_name, "rt-2", access_token="at-2", refresh_token="rt-2", expires_at=time.time() + 3600)
        cfg = {"API_KEY": "rt-2"}
        assert plugin._EXTRA_HEADERS["Authorization"](cfg) == "Bearer at-2"
        if "x-api-key" in plugin._EXTRA_HEADERS:
            assert plugin._EXTRA_HEADERS["x-api-key"](cfg) == "at-2"


def test_authorization_failure_does_not_raise(tmp_path, monkeypatch):
    plugin = _load("xai_oauth")
    oa = _pin_cache(plugin, tmp_path)
    monkeypatch.setattr(oa, "request_json", lambda url, **kwargs: (400, {"error": "invalid_grant"}))
    assert plugin._EXTRA_HEADERS["Authorization"]({"API_KEY": "unknown"}) == ""


# ── Kimi 套餐用量：access_token 失败时回退 API_KEY 直查 ───────────────


def test_kimi_usage_falls_back_to_raw_api_key_when_refresh_fails(tmp_path, monkeypatch):
    plugin = _load("kimi_coding_oauth")
    oa = _pin_cache(plugin, tmp_path)
    monkeypatch.setattr(oa, "request_json", lambda url, **kwargs: (400, {"error": "invalid_grant"}))

    calls = []
    fake_result = {"rolling": {"percent": 51, "reset_sec": 900}, "weekly": None, "monthly": None}

    def _fake_fetch(config, access_token=None):
        calls.append(access_token)
        return fake_result if access_token is None else None

    monkeypatch.setattr(plugin._usage(), "fetch_kimi_usages", _fake_fetch)
    assert plugin._fetch_usage({"API_KEY": "rt-no-cache"}) == fake_result
    assert calls == [None]


def test_kimi_usage_prefers_access_token_without_refetching(tmp_path, monkeypatch):
    plugin = _load("kimi_coding_oauth")
    oa = _pin_cache(plugin, tmp_path)
    oa.cache_put("kimi_coding", "rt-ok", access_token="at-ok", refresh_token="rt-ok", expires_at=time.time() + 3600)

    calls = []
    fake_result = {"rolling": {"percent": 20, "reset_sec": 600}, "weekly": None, "monthly": None}

    def _fake_fetch(config, access_token=None):
        calls.append(access_token)
        return fake_result

    monkeypatch.setattr(plugin._usage(), "fetch_kimi_usages", _fake_fetch)
    assert plugin._fetch_usage({"API_KEY": "rt-ok"}) == fake_result
    assert calls == ["at-ok"]


def test_kimi_usage_falls_back_when_access_token_query_fails(tmp_path, monkeypatch):
    plugin = _load("kimi_coding_oauth")
    oa = _pin_cache(plugin, tmp_path)
    oa.cache_put("kimi_coding", "rt-ok", access_token="at-ok", refresh_token="rt-ok", expires_at=time.time() + 3600)

    calls = []
    fake_result = {"rolling": None, "weekly": {"percent": 40, "reset_sec": 600}, "monthly": None}

    def _fake_fetch(config, access_token=None):
        calls.append(access_token)
        return None if access_token is not None else fake_result

    monkeypatch.setattr(plugin._usage(), "fetch_kimi_usages", _fake_fetch)
    assert plugin._fetch_usage({"API_KEY": "rt-ok"}) == fake_result
    assert calls == ["at-ok", None]


def test_kimi_usage_returns_none_and_logs_when_all_fail(tmp_path, monkeypatch):
    plugin = _load("kimi_coding_oauth")
    oa = _pin_cache(plugin, tmp_path)
    monkeypatch.setattr(oa, "request_json", lambda url, **kwargs: (400, {"error": "invalid_grant"}))
    monkeypatch.setattr(plugin._usage(), "fetch_kimi_usages", lambda config, access_token=None: None)

    assert plugin._fetch_usage({"API_KEY": "rt-bad"}) is None
    assert plugin._fetch_usage({"API_KEY": ""}) is None


# ── 登录（设备码）───────────────────────────────────────────────


def test_xai_device_login_primes_cache_and_returns_refresh_token(tmp_path, monkeypatch):
    plugin = _load("xai_oauth")
    oa = _pin_cache(plugin, tmp_path)
    monkeypatch.setattr(oa, "open_browser", lambda url: None)
    monkeypatch.setattr(oa, "copy_to_clipboard", lambda text: True)
    monkeypatch.setattr(oa, "interruptible_sleep", lambda seconds, cancel_event=None: None)

    calls = []

    def _fake_request(url, **kwargs):
        calls.append(url)
        if url == plugin.DEVICE_CODE_URL:
            return 200, {
                "device_code": "dc",
                "user_code": "UC-1",
                "verification_uri": "https://accounts.x.ai/device",
                "verification_uri_complete": "https://accounts.x.ai/device?code=UC-1",
                "interval": 1,
                "expires_in": 600,
            }
        if url == plugin.TOKEN_URL and kwargs["form_body"].get("grant_type") == plugin.DEVICE_GRANT:
            return 200, {"access_token": "at-x", "refresh_token": "rt-x", "expires_in": 3600}
        raise AssertionError(f"unexpected request {url} {kwargs}")

    monkeypatch.setattr(oa, "request_json", _fake_request)
    result = plugin._login(cancel_event=None)
    assert result["api_key"] == "rt-x"
    assert plugin._EXTRA_HEADERS["Authorization"]({"API_KEY": "rt-x"}) == "Bearer at-x"


def test_codex_device_login_and_headers(tmp_path, monkeypatch):
    plugin = _load("openai_codex_oauth")
    oa = _pin_cache(plugin, tmp_path)
    monkeypatch.setattr(oa, "open_browser", lambda url: None)
    monkeypatch.setattr(oa, "copy_to_clipboard", lambda text: True)
    monkeypatch.setattr(oa, "interruptible_sleep", lambda seconds, cancel_event=None: None)
    jwt = _fake_jwt("acc-1")

    def _fake_request(url, **kwargs):
        if url == plugin.DEVICE_USER_CODE_URL:
            return 200, {"device_auth_id": "d1", "user_code": "UC", "interval": "1"}
        if url == plugin.DEVICE_TOKEN_URL:
            return 200, {"authorization_code": "ac", "code_verifier": "cv"}
        if url == plugin.TOKEN_URL:
            body = kwargs["form_body"]
            assert body["grant_type"] == "authorization_code"
            assert body["redirect_uri"] == plugin.DEVICE_REDIRECT_URI
            return 200, {"access_token": jwt, "refresh_token": "rt-c", "expires_in": 3600}
        raise AssertionError(f"unexpected request {url}")

    monkeypatch.setattr(oa, "request_json", _fake_request)
    result = plugin._login(cancel_event=None)
    assert result["api_key"] == "rt-c"
    cfg = {"API_KEY": "rt-c"}
    assert plugin._EXTRA_HEADERS["Authorization"](cfg) == f"Bearer {jwt}"
    assert plugin._EXTRA_HEADERS["chatgpt-account-id"](cfg) == "acc-1"
    assert plugin._EXTRA_HEADERS["OpenAI-Beta"] == "responses=experimental"


def test_openrouter_login_returns_permanent_key(tmp_path, monkeypatch):
    plugin = _load("openrouter_oauth")
    oa = _pin_cache(plugin, tmp_path)

    class _FakeServer:
        redirect_uri = "http://127.0.0.1:9/oauth/callback/x"

        def __init__(self, *args, **kwargs):
            pass

        def wait(self, timeout_sec=280.0, cancel_event=None):
            return {"code": "code-1"}

        def close(self):
            pass

    monkeypatch.setattr(oa, "CallbackServer", _FakeServer)
    monkeypatch.setattr(oa, "open_browser", lambda url: None)

    def _fake_request(url, **kwargs):
        assert url == plugin.TOKEN_URL
        assert kwargs["json_body"]["code"] == "code-1"
        return 200, {"key": "sk-or-v1-abc"}

    monkeypatch.setattr(oa, "request_json", _fake_request)
    result = plugin._login(cancel_event=None)
    assert result["api_key"] == "sk-or-v1-abc"


# ── 模型列表钩子 ────────────────────────────────────────────────


def test_openrouter_models_hook_filters_non_text(tmp_path, monkeypatch):
    plugin = _load("openrouter_oauth")
    oa = _pin_cache(plugin, tmp_path)
    monkeypatch.setattr(
        oa,
        "request_json",
        lambda url, **kwargs: (
            200,
            {
                "data": [
                    {"id": "a/b", "architecture": {"modality": "text+image->text"}},
                    {"id": "img", "architecture": {"modality": "text->image"}},
                    {"id": "c/d"},
                ]
            },
        ),
    )
    assert plugin._fetch_models({"API_KEY": "k"}) == ["a/b", "c/d"]


def test_anthropic_models_hook_requires_login(tmp_path):
    plugin = _load("anthropic_oauth")
    _pin_cache(plugin, tmp_path)
    with pytest.raises(RuntimeError, match="尚未登录"):
        plugin._fetch_models({"API_KEY": ""})


def test_anthropic_refresh_failure_reports_relogin(tmp_path, monkeypatch):
    plugin = _load("anthropic_oauth")
    oa = _pin_cache(plugin, tmp_path)
    monkeypatch.setattr(oa, "request_json", lambda url, **kwargs: (401, {"error": "invalid_grant"}))
    with pytest.raises(RuntimeError, match="请重新登录"):
        plugin._fetch_models({"API_KEY": "dead-refresh"})


# ── 401 自愈钩子与模型协议适配器 ─────────────────────────────────


def test_auth_error_hook_only_on_refreshable_providers():
    with_hook = {"anthropic_oauth", "xai_oauth", "kimi_coding_oauth", "openai_codex_oauth"}
    for fname, *_ in _FILES:
        reg = _Registry()
        _load(fname).register(reg)
        caps = list(reg.items.values())[0].capabilities
        assert ("auth_error_hook" in caps) == (fname in with_hook), fname


def test_codex_adapter_forces_responses_protocol():
    from plugins.model_backend.registries.model_adapter_registry import ModelAdapterRegistry

    spec = importlib.util.spec_from_file_location(
        "_test_codex_adapter", _ADAPTERS_DIR / "codex_oauth_family.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    reg = ModelAdapterRegistry()
    mod.register({"model.adapter.register": reg.register})
    adapter = reg.resolve({"provider_name": "OpenAI Codex (OAuth)"})
    assert adapter is not None and adapter.id == "codex-oauth-family"
    flags = adapter.protocol_flags({"provider_name": "OpenAI Codex (OAuth)"})
    assert flags.protocol == "responses" and flags.use_responses_api is True

    by_url = reg.resolve({"API_URL": "https://chatgpt.com/backend-api/codex"})
    assert by_url is not None and by_url.id == "codex-oauth-family"
    # 其他配置不匹配
    assert mod.CodexOAuthFamilyAdapter().matches({"API_URL": "https://api.openai.com/v1"}) == 0


def test_callback_page_distinguishes_denial_and_pending_exchange():
    from importlib import import_module

    import httpx

    client = import_module("plugins.system-providers.providers._oauth_client")
    for query, title in (
        ("error=access_denied", "未授予访问权限"),
        ("error=server_error", "登录未完成"),
        ("code=test-code", "已收到授权码"),
        ("", "登录未完成"),
    ):
        server = client.CallbackServer(redirect_host="127.0.0.1")
        try:
            response = httpx.get(f"{server.redirect_uri}?{query}", trust_env=False)
            assert title in response.text and "登录已完成" not in response.text
            assert "test-code" not in response.text
            assert response.headers["cache-control"] == "no-store"
        finally:
            server.close()


def test_open_browser_prefers_host_capability(monkeypatch):
    from importlib import import_module

    import webbrowser

    client = import_module("plugins.system-providers.providers._oauth_client")
    seen, system = [], []
    monkeypatch.setattr(
        "drifox_zero.sdk.caps_for",
        lambda cap, **kw: lambda url: seen.append((cap, kw, url)) or True,
        raising=False,
    )
    monkeypatch.setattr(webbrowser, "open", lambda url: system.append(url) or True)
    assert client.open_browser("https://example.test/login")
    assert seen == [("browser.open", {"plugin": "system-providers", "surface": "ui"}, "https://example.test/login")]
    assert system == []


def test_open_browser_falls_back_to_system_browser(monkeypatch):
    from importlib import import_module

    import webbrowser

    client = import_module("plugins.system-providers.providers._oauth_client")
    system = []
    monkeypatch.setattr("drifox_zero.sdk.caps_for", lambda cap, **kw: None, raising=False)
    monkeypatch.setattr(webbrowser, "open", lambda url: system.append(url) or True)
    assert client.open_browser("https://example.test/login")
    assert system == ["https://example.test/login"]


def test_kimi_usage_success_does_not_repeat_failed_refresh(tmp_path, monkeypatch):
    from loguru import logger

    plugin = _load("kimi_coding_oauth")
    oa = _pin_cache(plugin, tmp_path)
    attempts, queries, warnings = [], [], []
    cfg = {"API_KEY": "local-test-key"}

    def refresh(*args, **kwargs):
        attempts.append(1)
        return 400, {"error": "invalid_grant"}

    def usage(config, access_token=None):
        queries.append(access_token)
        return {"rolling": {"percent": 23}}

    monkeypatch.setattr(oa, "request_json", refresh)
    monkeypatch.setattr(plugin._usage(), "fetch_kimi_usages", usage)
    sink = logger.add(warnings.append, level="WARNING", filter=lambda r: "Kimi" in r["message"])
    try:
        assert plugin._fetch_usage(cfg)["rolling"]["percent"] == 23
        oa.cache_put("kimi_coding", cfg["API_KEY"], retry_after=time.time() - 10)
        assert plugin._fetch_usage(cfg)["rolling"]["percent"] == 23
        assert len(attempts) == 1
        assert not warnings
        oa.cache_put("kimi_coding", cfg["API_KEY"], access_token="renewed", expires_at=time.time() + 3600)
        assert plugin._fetch_usage(cfg)
        assert queries == [None, None, "renewed"]
        assert plugin._authorization(cfg) == "Bearer renewed"
    finally:
        logger.remove(sink)
