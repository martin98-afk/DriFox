"""不同渠道的模型目录使用同一份筛选规则。"""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from plugins.model_backend.core.modelmeta import models_dev_sync
from plugins.model_backend.core.modelmeta.model_catalog import clean_provider_lists, recent_models
from plugins.model_backend.core.modelmeta.provider_save_plan import build_provider_save_plan
from plugins.model_backend.core.modelmeta.selection import provider_models
from plugins.model_backend.core.modelmeta.selector_data import build_selector_provider_data
from plugins.model_backend.registries.provider_registry import ProviderDef, ProviderRegistry
from plugins.foundation.utils.config import ProviderListValidator


@pytest.mark.parametrize(
    ("old", "keep"),
    [
        (["gpt-4o", "gpt-5.6", "gpt-6.1-sol"], ["gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.3-astra"]),
        (["openai/gpt-5.8"], ["openai/gpt-5.9-mini", "openai/gpt-5.10:free"]),
        (["claude-3-5-sonnet", "claude-sonnet-4-6"], ["claude-sonnet-5-5", "claude-sonnet-5.6", "claude-haiku-4-5"]),
        (["Qwen/Qwen2.5-72B", "qwen3-14b"], ["Qwen/Qwen3.8-27B", "qwen4-max"]),
        (["glm-4.7", "GLM-5"], ["zai-org/GLM-5.3", "glm-5.4", "glm-5.3-flash"]),
        (["grok-4.20-0309-reasoning", "grok-4.5"], ["grok-4.7", "grok-4.6"]),
        (["gemini-2.5-pro"], ["gemini-3.8-flash", "gemini-4-neon", "gemini-4-argon"]),
        (["minimax-m2.7"], ["MiniMax-M3.1-Flash", "MiniMax-M4-Highspeed"]),
        (["kimi-k2.8-preview"], ["kimi-k3-1", "kimi-k3.2-flash"]),
        (["muse-spark-1.1"], ["muse-spark-1.3", "muse-spark-1.2", "muse-ember-1.0"]),
        (
            ["deepseek-v4-flash", "deepseek-v4-flash-vision-exp", "deepseek-chat", "deepseek-reasoner"],
            ["deepseek-flash", "deepseek-v4-pro", "gateway/deepseek-v4-flash"],
        ),
        (["deepseek-v4-flash-0731"], ["deepseek-v4-flash", "deepseek-v4-pro-0813"]),
        (["claude-haiku-4-5-20251001"], ["claude-haiku-4-5", "claude-haiku-5-5"]),
        (["cohere/rerank-v3.5"], ["cohere/rerank-v4-fast", "cohere/rerank-v5-fast"]),
        (["o3-2025-04-16"], ["o3", "o3-pro", "o4-mini"]),
        (["zai/glm-4.6v"], ["zai/glm-5.3-flash", "zai/glm-5.4"]),
        (["gemini-2.5-pro-preview-06-05"], ["gemini-2.5-pro"]),
        (["gpt-4o-2024-08-06"], ["gpt-4o-2024-11-20", "gpt-4o-mini-2024-07-18"]),
        (["step-5-preview"], ["step-5", "step-5-preview-free"]),
        (["deepseek-v4.1-flash-1017-fast"], ["deepseek-v4.1-flash-1214-fast", "deepseek-v4.1-flash"]),
    ],
)
def test_recent_two_versions_and_snapshots(old, keep):
    assert recent_models([*old, *keep]) == keep
    assert recent_models(keep) == keep
    assert recent_models([*old, *keep], current=old[0]) == [old[0], *keep]


def test_unknown_deployments_and_only_option_are_preserved():
    models = ["gpt-6", "gpt-5", "corp/gpt-3", "gpt-4-custom", "auto", "local-1", "k3-256k"]
    assert recent_models(models) == models
    assert recent_models(["gpt-3.5-turbo"]) == ["gpt-3.5-turbo"]
    all_disabled = ["gpt-4", "gpt-5", "gpt-6"]
    assert recent_models(all_disabled, disabled=all_disabled) == ["gpt-5", "gpt-6"]
    assert recent_models(["gpt-4", "gpt-5", "gpt-6"], disabled=["gpt-5", "gpt-6"]) == ["gpt-4", "gpt-5", "gpt-6"]


def test_saved_list_and_sync_are_idempotent_and_keep_selection():
    row = {
        "config_id": "id",
        "provider_name": "Provider",
        "API_KEY": "test-key",
        "模型名称": "gpt-4",
        "模型列表": ["gpt-4", "gpt-5", "gpt-6", "gpt-6.1", "private/chat-1"],
        "模型关闭列表": ["gpt-5", "gpt-6"],
    }
    original = {"id": row}
    before = deepcopy(original)
    clean = ProviderListValidator().correct(original)
    assert original == before
    assert clean["id"] == {
        **row,
        "模型列表": ["gpt-4", "gpt-6", "gpt-6.1", "private/chat-1"],
        "模型关闭列表": ["gpt-6"],
    }
    assert clean_provider_lists(clean) is clean
    assert provider_models(row, "id") == ["gpt-4", "gpt-6.1", "private/chat-1"]
    assert build_selector_provider_data(original, "id")[0][0][1] == provider_models(row, "id")
    payload = build_provider_save_plan({"models": row["模型列表"], "model": "gpt-4"}, row, {}, row["模型关闭列表"])[
        "payload"
    ]
    assert payload["模型列表"] == clean["id"]["模型列表"]
    assert payload["模型关闭列表"] == ["gpt-6"]


def test_plugin_and_dynamic_lists_are_merged_per_provider(monkeypatch):
    reg = ProviderRegistry()
    monkeypatch.setattr(reg, "ensure_loaded", lambda: None)
    a = ProviderDef(name="A", default_model="glm-4", models=["glm-4", "glm-5", "glm-5.1"])
    reg.register(a)
    reg.register(ProviderDef(name="B", default_model="glm-4", models=["glm-4"]))
    catalog = {"A": ["glm-4", "glm-5.2", "glm-5.3", "private/old"]}
    monkeypatch.setattr(models_dev_sync, "get_dynamic_models", lambda: SimpleNamespace(provider_models=catalog))
    assert a.default_model in a.models
    assert reg.get_merged_provider_models() == {"A": ["glm-5.2", "glm-5.3", "private/old"], "B": ["glm-4"]}
    assert catalog["A"][0] == "glm-4"


def test_frontend_selection_projection_has_no_credentials_and_preserves_filters(monkeypatch):
    from plugins.model_backend.core.modelmeta import selection

    monkeypatch.setattr(selection, "constants", SimpleNamespace(get_merged_provider_models=lambda: {}))
    configs = {"a": {"display_name": "Alpha", "provider_name": "A", "API_KEY": "secret-fixture",
                     "API_URL": "https://example.invalid", "模型名称": "a-disabled",
                     "模型列表": ["a-good", "a-disabled"], "模型关闭列表": ["a-disabled"]}}
    before = deepcopy(configs)
    view = selection.frontend_selector_projection(configs, "a", has_saved=True)
    assert view == {"rows": [("Alpha", ["a-good"], True)], "aliases": {"Alpha": "a"},
                    "providers": {"Alpha": "A"}, "current_display": "Alpha", "loading": False}
    assert "secret-fixture" not in repr(view) and "example.invalid" not in repr(view)
    assert [item["value"] for item in selection.frontend_model_options(configs)] == ["Alpha:a-good"]
    assert configs == before


def test_frontend_selection_authority_drift_pending_and_global():
    from plugins.model_backend.core.modelmeta.selection import restore_frontend_selection

    configs = {"new-a": {"provider_name": "A", "name": "first", "模型名称": "a1"},
               "new-b": {"provider_name": "A", "name": "second", "模型名称": "b1"}}
    old = {"provider_name": "A", "name": "second"}
    assert restore_frontend_selection(configs, "old-b", "b-custom", old, anchored=True) == (
        "new-b", "b-custom", "identity-drift")
    assert restore_frontend_selection({}, "old-b", "b-custom", old, selected="new-a") == (
        "old-b", "b-custom", "pending")
    assert restore_frontend_selection(configs, "old-b", "b-custom", old, selected="new-a", force_global=True) == (
        "new-a", "a1", "default")
    # Ambiguity must not guess that either identity is the original config.
    assert restore_frontend_selection(configs, "old-b", "b-custom", {"provider_name": "A"}, anchored=True) == (
        "new-a", "a1", "default")
