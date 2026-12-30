# -*- coding: utf-8 -*-
"""Meta (OAuth) 服务商插件 + Meta Responses 协议适配器测试。

覆盖：
- 注册形态（独立 family / OAuth 分组 / 钩子齐全）
- 设备码登录 → identity token → mint API key → 缓存 → 动态 Authorization
- 短效 api_key 过期后自动重新 mint、401 自愈
- 模型列表钩子
- Meta 适配器强制 responses 协议（codefox preset meta 的 apiStyle = responses）
"""

import importlib.util
import time
from pathlib import Path

import pytest

_PROVIDERS_DIR = (
    Path(__file__).resolve().parents[2] / "plugins" / "system-providers" / "providers"
)
_ADAPTERS_DIR = (
    Path(__file__).resolve().parents[2] / "plugins" / "system-model-adapters" / "model_adapters"
)


def _load(name):
    path = _PROVIDERS_DIR / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_test_meta_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Registry:
    def __init__(self):
        self.items = {}

    def register(self, provider, source=""):
        self.items[provider.name] = provider


def _pin_cache(plugin, tmp_path):
    oa = plugin._shared()
    directory = tmp_path / "cache"
    directory.mkdir(parents=True, exist_ok=True)
    oa.cache_dir = lambda name: directory  # noqa: E731
    return oa


def _register_plugin():
    plugin = _load("meta_oauth")
    reg = _Registry()
    plugin.register(reg)
    return plugin, reg


def test_meta_oauth_registered_with_hooks():
    plugin, reg = _register_plugin()
    assert set(reg.items) == {"Meta (OAuth)"}
    p = reg.items["Meta (OAuth)"]
    assert p.api_url == "https://api.meta.ai/v1"
    assert p.family == "meta_oauth"
    assert p.models_dev_id == "meta"
    assert p.icon == "meta"
    caps = p.capabilities
    assert callable(caps["login_hook"])
    assert callable(caps["models_hook"])
    assert callable(caps["auth_error_hook"])
    assert callable(caps["extra_headers"]["Authorization"])
    assert "list_group" not in caps  # 显式声明会压掉 OAuth 自动分组


def test_meta_oauth_grouped_as_oauth(monkeypatch):
    from plugins.model_backend.registries.provider_registry import ProviderRegistry
    from plugins.qt_frontend.widgets.cards.settings.provider_setting_card import _group_of

    plugin = _load("meta_oauth")
    live = ProviderRegistry()
    plugin.register(live)
    monkeypatch.setattr(ProviderRegistry, "get_instance", staticmethod(lambda: live))
    assert _group_of("Meta (OAuth)", {}) == "OAuth"


def test_meta_device_login_mints_key_and_primes_cache(tmp_path, monkeypatch):
    plugin, _ = _register_plugin()
    oa = _pin_cache(plugin, tmp_path)
    monkeypatch.setattr(oa, "open_browser", lambda url: None)
    monkeypatch.setattr(oa, "copy_to_clipboard", lambda text: True)
    monkeypatch.setattr(oa, "interruptible_sleep", lambda seconds, cancel_event=None: None)

    calls = []
    state = {"polls": 0}

    def _fake_request(url, **kwargs):
        calls.append(url)
        if url == plugin.DEVICE_AUTHORIZATION_URL:
            return 200, {
                "device_code": "dc-1",
                "user_code": "UC-1",
                "verification_uri": "https://auth.meta.com/device",
                "interval": 1,
                "expires_in": 600,
            }
        if url == plugin.DEVICE_TOKEN_URL:
            state["polls"] += 1
            if state["polls"] == 1:
                return 400, {"error": "authorization_pending"}
            return 200, {"access_token": "identity-1"}
        if url == plugin.API_KEY_MINT_URL:
            assert kwargs["headers"]["Authorization"] == "Bearer identity-1"
            assert kwargs["headers"]["x-api-version"] == "1.0.0"
            return 200, {"api_key": "mk-1"}
        raise AssertionError(f"unexpected request {url}")

    monkeypatch.setattr(oa, "request_json", _fake_request)
    result = plugin._login(cancel_event=None)

    assert result["api_key"] == "identity-1"
    assert plugin._EXTRA_HEADERS["Authorization"]({"API_KEY": "identity-1"}) == "Bearer mk-1"
    assert calls.count(plugin.DEVICE_TOKEN_URL) == 2


def test_meta_expired_minted_key_is_reminted(tmp_path, monkeypatch):
    plugin, _ = _register_plugin()
    oa = _pin_cache(plugin, tmp_path)
    oa.cache_put("meta", "identity-1", access_token="mk-old", expires_at=1, issued_at=1)

    def _fake_request(url, **kwargs):
        assert url == plugin.API_KEY_MINT_URL
        return 200, {"api_key": "mk-new"}

    monkeypatch.setattr(oa, "request_json", _fake_request)
    assert plugin._EXTRA_HEADERS["Authorization"]({"API_KEY": "identity-1"}) == "Bearer mk-new"


def test_meta_force_refresh_and_dead_session(tmp_path, monkeypatch):
    plugin, _ = _register_plugin()
    oa = _pin_cache(plugin, tmp_path)
    # 缓存里有旧 key（issued_at 很早 → 允许强制重签）
    oa.cache_put("meta", "identity-1", access_token="mk-old", expires_at=time.time() + 3600, issued_at=1)

    monkeypatch.setattr(oa, "request_json", lambda url, **kwargs: (200, {"api_key": "mk-new"}))
    assert plugin._force_refresh({"API_KEY": "identity-1"}) is True
    assert plugin._EXTRA_HEADERS["Authorization"]({"API_KEY": "identity-1"}) == "Bearer mk-new"

    # mint 401/403 = 会话彻底失效 → 返回 False，Authorization 不抛异常
    monkeypatch.setattr(oa, "request_json", lambda url, **kwargs: (401, {"error": "invalid_token"}))
    oa.cache_put("meta", "identity-2", access_token="mk-old", expires_at=1, issued_at=1)
    assert plugin._force_refresh({"API_KEY": "identity-2"}) is False
    assert plugin._EXTRA_HEADERS["Authorization"]({"API_KEY": "identity-2"}) == ""


def test_meta_models_hook(tmp_path, monkeypatch):
    plugin, _ = _register_plugin()
    oa = _pin_cache(plugin, tmp_path)
    oa.cache_put("meta", "identity-3", access_token="mk-3", expires_at=time.time() + 3600, issued_at=1)

    def _fake_request(url, **kwargs):
        assert url == plugin.MODELS_URL
        assert kwargs["headers"]["Authorization"] == "Bearer mk-3"
        return 200, {"data": [{"id": "muse-ember-1.1"}, {"id": "muse-spark-1.3"}]}

    monkeypatch.setattr(oa, "request_json", _fake_request)
    assert plugin._fetch_models({"API_KEY": "identity-3"}) == ["muse-ember-1.1", "muse-spark-1.3"]

    with pytest.raises(RuntimeError, match="尚未登录"):
        plugin._fetch_models({"API_KEY": ""})


def test_meta_adapter_forces_responses_protocol():
    from plugins.model_backend.registries.model_adapter_registry import ModelAdapterRegistry

    spec = importlib.util.spec_from_file_location(
        "_test_meta_adapter", _ADAPTERS_DIR / "meta_family.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    reg = ModelAdapterRegistry()
    mod.register({"model.adapter.register": reg.register})
    for cfg in (
        {"provider_name": "Meta"},
        {"provider_name": "Meta (OAuth)"},
        {"API_URL": "https://api.meta.ai/v1"},
    ):
        adapter = reg.resolve(cfg)
        assert adapter is not None and adapter.id == "meta-family", cfg
        flags = adapter.protocol_flags(cfg)
        assert flags.protocol == "responses" and flags.use_responses_api is True

    assert mod.MetaFamilyAdapter().matches({"API_URL": "https://api.openai.com/v1"}) == 0
