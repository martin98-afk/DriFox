# -*- coding: utf-8 -*-
"""models.dev 同步模块的单元测试。"""

import json
import threading
import time
from pathlib import Path

import pytest

from plugins.conversation_engine.core.modelmeta import models_dev_sync as sync


# ============================================================
# _transform_model
# ============================================================
def test_transform_model_basic():
    info = {
        "description": "Test model",
        "release_date": "2026-01-01",
        "modalities": {"input": ["text"], "output": ["text"]},
        "limit": {"context": 128000, "output": 4096},
        "reasoning": True,
        "reasoning_options": [{"type": "effort"}],
    }
    result = sync._transform_model("openai", "gpt-test", info)
    assert result is not None
    assert result["context_limit"] == 128000
    assert result["max_output_tokens"] == 4096
    assert result["supports_vision"] is False
    assert result["supports_thinking"] is True
    assert result["thinking_param"] == "reasoning_effort"
    assert result["source"] == "models.dev"


def test_transform_model_toggle():
    info = {
        "modalities": {"input": ["text", "image"], "output": ["text"]},
        "limit": {"context": 64000},
        "reasoning": True,
        "reasoning_options": [{"type": "toggle"}],
    }
    result = sync._transform_model("zhipuai", "glm-test", info)
    assert result["supports_vision"] is True
    assert result["thinking_param"] == "thinking"
    assert "max_output_tokens" not in result


def test_transform_model_no_reasoning():
    info = {
        "modalities": {"input": ["text"], "output": ["text"]},
        "limit": {"context": 8192, "output": 4096},
        "reasoning": False,
    }
    result = sync._transform_model("openai", "gpt-test", info)
    assert result["supports_thinking"] is False
    assert "thinking_param" not in result


def test_transform_model_reasoning_without_options_no_controls():
    """reasoning=True 但 reasoning_options=[] → 思考不可控，不显示思考开关。

    思考开关 ≠ 会思考：models.dev 未给出控制方式时未知，保守不误报。
    """
    info = {
        "modalities": {"input": ["text"], "output": ["text"]},
        "limit": {"context": 200000},
        "reasoning": True,
        "reasoning_options": [],
    }
    result = sync._transform_model("opencode", "some-reasoning-model", info)
    assert result["supports_thinking"] is False
    assert "thinking_param" not in result


def test_transform_model_reasoning_options_empty_type_no_controls():
    """reasoning_options 存在但 type 缺失/为空 → 控制方式未知，不显示思考开关。"""
    info = {
        "modalities": {"input": ["text"], "output": ["text"]},
        "limit": {"context": 200000},
        "reasoning": True,
        "reasoning_options": [{"type": ""}],
    }
    result = sync._transform_model("opencode", "some-reasoning-model", info)
    assert result["supports_thinking"] is False
    assert "thinking_param" not in result


def test_transform_model_reasoning_with_toggle_controls():
    """reasoning_options 明确 type=toggle → 支持思考开关（thinking）。"""
    info = {
        "modalities": {"input": ["text"], "output": ["text"]},
        "limit": {"context": 200000},
        "reasoning": True,
        "reasoning_options": [{"type": "toggle"}],
    }
    result = sync._transform_model("opencode", "some-reasoning-model", info)
    assert result["supports_thinking"] is True
    assert result["thinking_param"] == "thinking"


def test_transform_model_reasoning_effort_budget_controls():
    """effort / budget_tokens 也算可控思考，标记支持思考开关。"""
    info_template = {
        "modalities": {"input": ["text"], "output": ["text"]},
        "limit": {"context": 200000},
        "reasoning": True,
    }
    for opt, expected in ({"type": "effort"}, "reasoning_effort"), ({"type": "budget_tokens"}, "thinking_budget"):
        info = {**info_template, "reasoning_options": [opt]}
        result = sync._transform_model("opencode", "some-reasoning-model", info)
        assert result["supports_thinking"] is True
        assert result["thinking_param"] == expected


def test_transform_model_effort_values_collected():
    """effort 带 values（如 ["high", "max"]）→ 存入 reasoning_effort_values 供 UI 渲染。"""
    info = {
        "modalities": {"input": ["text"], "output": ["text"]},
        "limit": {"context": 200000},
        "reasoning": True,
        "reasoning_options": [{"type": "effort", "values": ["high", "max"]}],
    }
    result = sync._transform_model("openai", "effort-model", info)
    assert result["supports_thinking"] is True
    assert result["thinking_param"] == "reasoning_effort"
    assert result["reasoning_effort_values"] == ["high", "max"]


def test_transform_model_effort_values_empty_no_field():
    """effort 无 values / values 为空 → 不写 reasoning_effort_values，UI 回退固定默认。"""
    info_template = {
        "modalities": {"input": ["text"], "output": ["text"]},
        "limit": {"context": 200000},
        "reasoning": True,
    }
    for options in ([{"type": "effort"}], [{"type": "effort", "values": []}]):
        info = {**info_template, "reasoning_options": options}
        result = sync._transform_model("openai", "effort-model", info)
        assert result["thinking_param"] == "reasoning_effort"
        assert "reasoning_effort_values" not in result


def test_transform_model_effort_after_toggle_effort_wins():
    """toggle 与 effort 并存（如 deepseek-v4，toggle 在前）→ effort 优先，
    thinking_param 统一为 reasoning_effort 并与收集的 values 一致。

    旧行为：thinking_param 取首个可映射 type（toggle → "thinking"），
    导致思考等级 UI 不显示、请求只发 thinking 布尔而强度不生效。
    """
    info = {
        "modalities": {"input": ["text"], "output": ["text"]},
        "limit": {"context": 200000},
        "reasoning": True,
        "reasoning_options": [
            {"type": "toggle"},
            {"type": "effort", "values": ["low", "high"]},
        ],
    }
    result = sync._transform_model("opencode", "hybrid-model", info)
    assert result["thinking_param"] == "reasoning_effort"
    assert result["reasoning_effort_values"] == ["low", "high"]


def test_transform_model_cost():
    """cost 四字段完整解析，原样保留不换算。"""
    info = {
        "modalities": {"input": ["text"], "output": ["text"]},
        "limit": {"context": 128000},
        "cost": {"input": 0.6, "output": 3, "cache_read": 0.1, "cache_write": 0},
    }
    result = sync._transform_model("zhipuai", "glm-test", info)
    assert result["cost"] == {"input": 0.6, "output": 3, "cache_read": 0.1, "cache_write": 0}


def test_transform_model_cost_missing():
    """models.dev 未提供 cost → 各字段为 None，不报错。"""
    info = {
        "modalities": {"input": ["text"], "output": ["text"]},
        "limit": {"context": 128000},
    }
    result = sync._transform_model("openai", "gpt-test", info)
    assert result["cost"] == {"input": None, "output": None, "cache_read": None, "cache_write": None}


def test_transform_model_cost_partial():
    """cost 部分字段缺失 → 缺失位为 None。"""
    info = {
        "modalities": {"input": ["text"], "output": ["text"]},
        "limit": {"context": 128000},
        "cost": {"input": 1, "output": 3.2},
    }
    result = sync._transform_model("openai", "gpt-test", info)
    assert result["cost"]["input"] == 1
    assert result["cost"]["output"] == 3.2
    assert result["cost"]["cache_read"] is None
    assert result["cost"]["cache_write"] is None


def test_transform_model_missing_context():
    info = {
        "modalities": {"input": ["text"], "output": ["text"]},
        "limit": {"output": 4096},
        "reasoning": False,
    }
    assert sync._transform_model("openai", "gpt-test", info) is None


# ============================================================
# _parse_models_dev_data
# ============================================================
@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "utf-32"])
def test_catalog_keeps_last_provider_and_nested_values(encoding):
    raw = r''' { "ignore": {"nested": ["}", ",", "\""]}, "自定义": false, "\u81ea定义": {"models": {}} } '''
    assert sync._decode_provider_catalog(raw.encode(encoding), {"自定义"}) == {"自定义": {"models": {}}}


def test_catalog_validates_ignored_provider_utf8():
    with pytest.raises(UnicodeDecodeError):
        sync._decode_provider_catalog(b'{"p":{},"unused":"\xff"}', {"p"})


def test_catalog_keeps_legacy_stdlib_values():
    import math

    data = sync._decode_provider_catalog(br'{"p":[1e1000,NaN,"\ud800"]}', {"p"})
    overflow, nan, surrogate = data["p"]
    assert overflow == float("inf") and math.isnan(nan) and surrogate == "\ud800"


@pytest.mark.parametrize("bad_catalog", [b"[]", b'{"x":1,}', b'{"x":{"y":}}', b'{"x":1}junk', b'{"x" 1}', b'{"x":1'])
def test_invalid_remote_catalog_uses_next_source(monkeypatch, bad_catalog):
    replies = iter([bad_catalog, b'{"p":{"models":{"m":{"limit":{"context":123}}}}}'])
    monkeypatch.setattr(sync, "_fetch_url", lambda url, timeout: next(replies))
    monkeypatch.setattr(sync, "_get_models_dev_map", lambda: {"Custom": "p"})
    catalog, source = sync._fetch_remote()
    assert source == sync.MODELS_DEV_API_URL
    assert catalog[0] == {"Custom": ["m"]}


def test_catalog_transforms_each_provider_before_decoding_the_next(monkeypatch):
    import msgspec

    # 按插件顺序合并，同名模型的能力不能因响应中的服务商顺序变化而漂移。
    mapping = {"First": "a", "Second": "b", "Alias": "a"}
    monkeypatch.setattr(sync, "_get_models_dev_map", lambda: mapping)
    raw = b'{"b":{"models":{"m":{"limit":{"context":16}}}},"a":{"models":{"m":{"limit":{"context":32}},"second":{"limit":{"context":8}}}}}'
    expected = sync._parse_models_dev_data(json.loads(raw))
    steps = []
    decode = msgspec.json.decode
    transform = sync._transform_model

    def track_decode(value, **kwargs):
        result = decode(value, **kwargs)
        if isinstance(result, dict) and "limit" in result:
            steps.append("decode")
        return result

    def track_transform(provider, model, info):
        steps.append(provider)
        return transform(provider, model, info)

    monkeypatch.setattr(msgspec.json, "decode", track_decode)
    monkeypatch.setattr(sync, "_transform_model", track_transform)
    assert sync._parse_models_dev_data(raw) == expected
    assert steps[:4] == ["decode", "a", "decode", "a"]


def test_catalog_skips_invalid_providers_and_preserves_empty_partitions(monkeypatch):
    monkeypatch.setattr(sync, "_get_models_dev_map", lambda: {"A": "a", "B": "b", "C": "c", "D": "d"})
    raw = b'{"a":false,"b":{"models":["bad"]},"c":{"models":null},"d":{"models":{}}}'
    for data in (raw, json.loads(raw)):
        assert sync._parse_models_dev_data(data)[2] == {"c": {}, "d": {}}


def test_catalog_deferred_decode_keeps_legacy_values(monkeypatch):
    monkeypatch.setattr(sync, "_get_models_dev_map", lambda: {"Test": "p"})
    raw = br'{"p":{"models":{"m":{"description":"\ud800","limit":{"context":128}}}}}'
    assert sync._parse_models_dev_data(raw) == sync._parse_models_dev_data(json.loads(raw))


def test_parse_models_dev_data_filters_whitelist(monkeypatch):
    # 白名单来自 providers 插件（运行时变化），mock 固定映射避免依赖插件环境
    monkeypatch.setattr(sync, "_get_models_dev_map", lambda: {"OpenAI": "openai", "OpenCode Zen": "opencode"})
    data = {
        "openai": {
            "models": {
                "gpt-test": {
                    "modalities": {"input": ["text"], "output": ["text"]},
                    "limit": {"context": 128000},
                    "reasoning": True,
                    "reasoning_options": [{"type": "effort"}],
                }
            }
        },
        "opencode": {
            "models": {
                "opencode-test": {
                    "modalities": {"input": ["text"], "output": ["text"]},
                    "limit": {"context": 200000},
                    "reasoning": True,
                    "reasoning_options": [],
                }
            }
        },
        "unknown-provider": {
            "models": {
                "some-model": {
                    "modalities": {"input": ["text"], "output": ["text"]},
                    "limit": {"context": 128000},
                    "reasoning": False,
                }
            }
        },
    }
    provider_models, caps, partitioned = sync._parse_models_dev_data(data)
    assert "OpenAI" in provider_models
    assert "OpenCode Zen" in provider_models
    assert "gpt-test" in provider_models["OpenAI"]
    assert "opencode-test" in provider_models["OpenCode Zen"]
    assert "unknown-provider" not in provider_models
    assert caps["gpt-test"]["thinking_param"] == "reasoning_effort"
    # opencode-test: reasoning=True 但 reasoning_options=[] → 无控制方式，不支持思考开关
    assert caps["opencode-test"]["supports_thinking"] is False
    assert "thinking_param" not in caps["opencode-test"]
    # 分区索引（P1-22）：provider_id → model_id → caps，不合并
    assert partitioned["openai"]["gpt-test"]["context_limit"] == 128000
    assert partitioned["opencode"]["opencode-test"]["supports_thinking"] is False
    assert "unknown-provider" not in partitioned


# ============================================================
# _merge_model_caps（跨 provider 同名合并）
# ============================================================
def test_merge_model_caps_thinking_optimistic():
    """同名模型：后 provider 无思考不降级前 provider 的思考支持。"""
    existing = {"supports_thinking": True, "thinking_param": "thinking", "context_limit": 262144}
    new = {"supports_thinking": False, "context_limit": 131072}
    merged = sync._merge_model_caps(existing, new)
    assert merged["supports_thinking"] is True
    # new 无 thinking_param → 保留 existing
    assert merged["thinking_param"] == "thinking"
    # new 有 context_limit → 取 new
    assert merged["context_limit"] == 131072


def test_merge_model_caps_reverse_order_still_optimistic():
    """反向：前 provider 无思考、后 provider 有思考 → 合并后仍支持思考。"""
    existing = {"supports_thinking": False, "context_limit": 131072}
    new = {"supports_thinking": True, "thinking_param": "reasoning_effort"}
    merged = sync._merge_model_caps(existing, new)
    assert merged["supports_thinking"] is True
    assert merged["thinking_param"] == "reasoning_effort"


def test_merge_model_caps_cost_field_merge():
    """cost 字段级合并：new 非 None 覆盖，None 保留 existing。"""
    existing = {"cost": {"input": 0.6, "output": 3, "cache_read": 0.1, "cache_write": None}}
    new = {"cost": {"input": 0.8, "output": None, "cache_read": None, "cache_write": 0.5}}
    merged = sync._merge_model_caps(existing, new)
    assert merged["cost"]["input"] == 0.8
    assert merged["cost"]["output"] == 3
    assert merged["cost"]["cache_read"] == 0.1
    assert merged["cost"]["cache_write"] == 0.5


def test_merge_model_caps_effort_values_new_wins():
    """reasoning_effort_values：new 有值取 new，无值保留 existing。"""
    existing = {"reasoning_effort_values": ["low", "high"]}
    new = {"reasoning_effort_values": ["high", "max"]}
    merged = sync._merge_model_caps(existing, new)
    assert merged["reasoning_effort_values"] == ["high", "max"]

    merged2 = sync._merge_model_caps(existing, {"context_limit": 123})
    assert merged2["reasoning_effort_values"] == ["low", "high"]


# ============================================================
# get_model_capabilities（动态为准：models.dev 有数据则硬编码不参与思考判定）
# ============================================================
def test_get_model_capabilities_dynamic_false_overrides_hardcode(monkeypatch):
    """动态 supports_thinking=False 时，硬编码 True 不再拉回（models.dev 完全为准）。

    如 MiniMax-M2.7：硬编码标 supports_thinking=True，但 models.dev 无
    reasoning_options → 动态 False → 最终 False（思考开关不显示）。
    """
    from plugins.conversation_engine.core.modelmeta import model_capabilities as mc

    dynamic = sync.DynamicModelsResult(
        provider_models={},
        model_capabilities={"kimi-k2.5": {"supports_thinking": False, "context_limit": 999}},
        from_cache=False,
        fetched_at=None,
    )
    monkeypatch.setattr(sync, "get_dynamic_models", lambda: dynamic)
    result = mc.get_model_capabilities("kimi-k2.5")
    assert result["supports_thinking"] is False  # 动态为准，硬编码不参与
    assert result["context_limit"] == 999  # 非思考字段动态优先


def test_get_model_capabilities_dynamic_false_when_no_hardcode(monkeypatch):
    """硬编码无记录 + 动态 False → False。"""
    from plugins.conversation_engine.core.modelmeta import model_capabilities as mc

    dynamic = sync.DynamicModelsResult(
        provider_models={},
        model_capabilities={"brand-new-model": {"supports_thinking": False, "context_limit": 12345}},
        from_cache=False,
        fetched_at=None,
    )
    monkeypatch.setattr(sync, "get_dynamic_models", lambda: dynamic)
    result = mc.get_model_capabilities("brand-new-model")
    assert result["supports_thinking"] is False
    assert result["context_limit"] == 12345


def test_get_model_capabilities_dynamic_missing_uses_hardcode(monkeypatch):
    """models.dev 查不到该模型（动态 None）→ 硬编码兜底生效。"""
    from plugins.conversation_engine.core.modelmeta import model_capabilities as mc

    dynamic = sync.DynamicModelsResult(provider_models={}, model_capabilities={}, from_cache=False, fetched_at=None)
    monkeypatch.setattr(sync, "get_dynamic_models", lambda: dynamic)
    result = mc.get_model_capabilities("glm-4-flash")
    assert result["supports_thinking"] is True  # 硬编码兜底
    assert result["thinking_param"] == "thinking"


def test_get_model_capabilities_dynamic_thinking_fields_replace_hardcode(monkeypatch):
    """动态有思考字段时，硬编码的 thinking_param 残留不混入（思考字段整体以动态为准）。"""
    from plugins.conversation_engine.core.modelmeta import model_capabilities as mc

    dynamic = sync.DynamicModelsResult(
        provider_models={},
        # 动态只有 supports_thinking=False，无 thinking_param → 硬编码的
        # thinking_param="thinking" 不应混入结果造成矛盾状态
        model_capabilities={"minimax-m2.5": {"supports_thinking": False, "context_limit": 512000}},
        from_cache=False,
        fetched_at=None,
    )
    monkeypatch.setattr(sync, "get_dynamic_models", lambda: dynamic)
    result = mc.get_model_capabilities("minimax-m2.5")
    assert result["supports_thinking"] is False
    assert "thinking_param" not in result


def test_get_model_capabilities_effort_values_from_dynamic(monkeypatch):
    """动态能力里的 reasoning_effort_values 应透传到 get_model_capabilities 结果。"""
    from plugins.conversation_engine.core.modelmeta import model_capabilities as mc

    dynamic = sync.DynamicModelsResult(
        provider_models={},
        model_capabilities={
            "effort-model": {
                "supports_thinking": True,
                "thinking_param": "reasoning_effort",
                "reasoning_effort_values": ["high", "max"],
                "context_limit": 200000,
            }
        },
        from_cache=False,
        fetched_at=None,
    )
    monkeypatch.setattr(sync, "get_dynamic_models", lambda: dynamic)
    result = mc.get_model_capabilities("effort-model")
    assert result["reasoning_effort_values"] == ["high", "max"]


def test_apply_model_defaults_effort_values_first_as_default(monkeypatch):
    """思考等级默认值：模型有 effort values → 取第一个；无 → 回退 medium。"""
    from plugins.conversation_engine.core.modelmeta import model_capabilities as mc

    def _fake_dynamic(model_caps):
        return sync.DynamicModelsResult(
            provider_models={}, model_capabilities=model_caps, from_cache=False, fetched_at=None
        )

    # 有 values：默认取 values[0]（如 ["high", "max"] → "high"，medium 不合法）
    monkeypatch.setattr(
        sync,
        "get_dynamic_models",
        lambda: _fake_dynamic(
            {
                "effort-model": {
                    "supports_thinking": True,
                    "thinking_param": "reasoning_effort",
                    "reasoning_effort_values": ["high", "max"],
                    "context_limit": 200000,
                }
            }
        ),
    )
    result = mc.apply_model_defaults({}, "effort-model")
    assert result["思考等级"] == "high"

    # 无 values：回退固定默认 medium
    monkeypatch.setattr(
        sync,
        "get_dynamic_models",
        lambda: _fake_dynamic(
            {
                "no-values-model": {
                    "supports_thinking": True,
                    "thinking_param": "reasoning_effort",
                    "context_limit": 200000,
                }
            }
        ),
    )
    result = mc.apply_model_defaults({}, "no-values-model")
    assert result["思考等级"] == "medium"

    # toggle 型思考（无强度概念）→ 不注入思考等级
    monkeypatch.setattr(
        sync,
        "get_dynamic_models",
        lambda: _fake_dynamic(
            {
                "toggle-model": {
                    "supports_thinking": True,
                    "thinking_param": "thinking",
                    "context_limit": 200000,
                }
            }
        ),
    )
    result = mc.apply_model_defaults({}, "toggle-model")
    assert result["思考模式"] is True
    assert "思考等级" not in result


# ============================================================
# cache helpers
# ============================================================
def test_is_cache_valid(tmp_path: Path):
    valid = {
        "_cached_at": time.time(),
        "_schema_version": sync.CACHE_SCHEMA_VERSION,
        "_content_version": sync.CACHE_CONTENT_VERSION,
    }
    invalid = {"_cached_at": time.time() - sync.CACHE_TTL_SECONDS - 1, "_schema_version": sync.CACHE_SCHEMA_VERSION}
    missing = {}
    assert sync._is_cache_valid(valid) is True
    assert sync._is_cache_valid(invalid) is False
    assert sync._is_cache_valid(missing) is False
    assert sync._is_cache_valid(None) is False


def test_is_cache_valid_schema_mismatch(tmp_path: Path):
    """schema 版本不匹配 → 缓存结构无效，触发重拉（让旧缓存带上新字段）。"""
    old = {"_cached_at": time.time(), "_schema_version": 1}
    assert sync._is_cache_valid(old) is False


def test_is_cache_valid_ignores_content_version(tmp_path: Path):
    """_is_cache_valid 只判结构（schema + TTL），内容版本由刷新决策单独处理。

    这样旧缓存（内容版本偏低）仍可临时服务主线程，不会让 UI 短暂空白。
    """
    # 内容版本偏低：结构仍有效
    stale = {
        "_cached_at": time.time(),
        "_schema_version": sync.CACHE_SCHEMA_VERSION,
        "_content_version": sync.CACHE_CONTENT_VERSION - 1,
    }
    assert sync._is_cache_valid(stale) is True
    # 完全没有 content_version 的旧缓存：结构仍有效
    legacy = {"_cached_at": time.time(), "_schema_version": sync.CACHE_SCHEMA_VERSION}
    assert sync._is_cache_valid(legacy) is True
    # 内容版本匹配：有效
    fresh = {
        "_cached_at": time.time(),
        "_schema_version": sync.CACHE_SCHEMA_VERSION,
        "_content_version": sync.CACHE_CONTENT_VERSION,
    }
    assert sync._is_cache_valid(fresh) is True


def test_is_content_version_stale(tmp_path: Path):
    """_is_content_version_stale：内容版本偏低或缺缺失 → 视为需刷新。"""
    fresh = {
        "_cached_at": time.time(),
        "_schema_version": sync.CACHE_SCHEMA_VERSION,
        "_content_version": sync.CACHE_CONTENT_VERSION,
    }
    stale = {
        "_cached_at": time.time(),
        "_schema_version": sync.CACHE_SCHEMA_VERSION,
        "_content_version": sync.CACHE_CONTENT_VERSION - 1,
    }
    legacy = {"_cached_at": time.time(), "_schema_version": sync.CACHE_SCHEMA_VERSION}
    assert sync._is_content_version_stale(fresh) is False
    assert sync._is_content_version_stale(stale) is True
    # 上线前的旧缓存（无 _content_version）→ 视为偏低，需强制重拉
    assert sync._is_content_version_stale(legacy) is True
    assert sync._is_content_version_stale(None) is False


def test_load_dynamic_models_refetches_when_content_stale(monkeypatch, tmp_path: Path):
    """内容版本偏低（schema 仍有效）→ 仍触发网络重拉，及时用上新逻辑。

    解决：开发者改了产出逻辑（映射/解析/免费模型源等），用户 24h 内的旧
    缓存不会自动重拉、看不到新效果的问题。
    """
    cache = {
        "_cached_at": time.time(),
        "_schema_version": sync.CACHE_SCHEMA_VERSION,
        "_content_version": sync.CACHE_CONTENT_VERSION - 1,
        "provider_models": {"OpenAI": ["gpt-old"]},
        "model_capabilities": {},
    }
    sync._save_cache(cache, tmp_path / "cache.json")

    remote_data = {
        "openai": {
            "models": {
                "gpt-new": {
                    "modalities": {"input": ["text"], "output": ["text"]},
                    "limit": {"context": 128000},
                    "reasoning": False,
                }
            }
        }
    }
    monkeypatch.setattr(sync, "_get_models_dev_map", lambda: {"OpenAI": "openai"})
    monkeypatch.setattr(sync, "_fetch_url", lambda url, timeout: json.dumps(remote_data).encode())
    result = sync.load_dynamic_models(cache_path=tmp_path / "cache.json")
    # 内容版本偏低 → 忽略旧缓存、拉取远程新数据
    assert result.provider_models["OpenAI"] == ["gpt-new"]
    assert result.from_cache is False
    # 重拉后落盘缓存带上最新内容版本
    saved = sync._load_cache(tmp_path / "cache.json")
    assert saved["_content_version"] == sync.CACHE_CONTENT_VERSION


# ============================================================
# normalize_reasoning_effort（等级校验：无效回退中间值）
# ============================================================
def test_normalize_reasoning_effort_valid_kept():
    from plugins.conversation_engine.core.modelmeta.model_capabilities import normalize_reasoning_effort

    assert normalize_reasoning_effort("high", ["low", "medium", "high"]) == "high"
    assert normalize_reasoning_effort("MAX", ["high", "max"]) == "max"  # 大小写不敏感，保留 values 原大小写


def test_normalize_reasoning_effort_invalid_fallback_middle():
    from plugins.conversation_engine.core.modelmeta.model_capabilities import normalize_reasoning_effort

    # 保存值不在可选值中 → 回退 values 中间配置（models.dev 顺序即强度升序）
    assert normalize_reasoning_effort("high", ["low", "medium"]) == "low"
    assert normalize_reasoning_effort("deep", ["low", "medium", "high"]) == "medium"
    assert normalize_reasoning_effort("", ["low", "medium", "high"]) == "medium"
    # 偶数个可选值取偏保守项（下中位）
    assert normalize_reasoning_effort("low", ["high", "max"]) == "high"


def test_normalize_reasoning_effort_no_values_passthrough():
    from plugins.conversation_engine.core.modelmeta.model_capabilities import normalize_reasoning_effort

    # 模型无 reasoning_effort_values 数据 → 不拦截，保持原值/默认
    assert normalize_reasoning_effort("high", None) == "high"
    assert normalize_reasoning_effort("", []) == "medium"


def test_save_and_load_cache(tmp_path: Path):
    path = tmp_path / "cache.json"
    data = {
        "_cached_at": time.time(),
        "_schema_version": sync.CACHE_SCHEMA_VERSION,
        "_content_version": sync.CACHE_CONTENT_VERSION,
        "provider_models": {},
        "model_capabilities": {},
    }
    sync._save_cache(data, path)
    loaded = sync._load_cache(path)
    assert loaded is not None
    assert loaded["_cached_at"] == data["_cached_at"]
    assert loaded["_schema_version"] == sync.CACHE_SCHEMA_VERSION


# ============================================================
# load_dynamic_models
# ============================================================
def test_load_dynamic_models_uses_cache_when_valid(monkeypatch, tmp_path: Path):
    cache = {
        "_cached_at": time.time(),
        "_schema_version": sync.CACHE_SCHEMA_VERSION,
        "_content_version": sync.CACHE_CONTENT_VERSION,
        "provider_models": {"OpenAI": ["gpt-cached"]},
        "model_capabilities": {"gpt-cached": {"context_limit": 123}},
    }
    sync._save_cache(cache, tmp_path / "cache.json")

    fetch_called = False

    def _fake_fetch():
        nonlocal fetch_called
        fetch_called = True
        return None, "https://fake"

    monkeypatch.setattr(sync, "_fetch_remote", _fake_fetch)
    result = sync.load_dynamic_models(cache_path=tmp_path / "cache.json")
    assert fetch_called is False
    assert result.provider_models["OpenAI"] == ["gpt-cached"]


def test_load_dynamic_models_fetches_when_expired(monkeypatch, tmp_path: Path):
    expired = {
        "_cached_at": time.time() - sync.CACHE_TTL_SECONDS - 1,
        "provider_models": {"OpenAI": ["gpt-old"]},
        "model_capabilities": {},
    }
    sync._save_cache(expired, tmp_path / "cache.json")

    remote_data = {
        "openai": {
            "models": {
                "gpt-new": {
                    "modalities": {"input": ["text"], "output": ["text"]},
                    "limit": {"context": 128000},
                    "reasoning": False,
                }
            }
        }
    }
    monkeypatch.setattr(sync, "_get_models_dev_map", lambda: {"OpenAI": "openai"})
    monkeypatch.setattr(sync, "_fetch_url", lambda url, timeout: json.dumps(remote_data).encode())
    result = sync.load_dynamic_models(cache_path=tmp_path / "cache.json")
    assert "gpt-new" in result.provider_models["OpenAI"]


def test_load_dynamic_models_fallback_to_stale_cache(monkeypatch, tmp_path: Path):
    stale = {
        "_cached_at": time.time() - sync.CACHE_TTL_SECONDS - 1,
        "provider_models": {"OpenAI": ["gpt-stale"]},
        "model_capabilities": {},
    }
    sync._save_cache(stale, tmp_path / "cache.json")
    monkeypatch.setattr(sync, "_fetch_remote", lambda timeout=30.0: (None, "https://fake"))
    result = sync.load_dynamic_models(cache_path=tmp_path / "cache.json")
    assert result.provider_models["OpenAI"] == ["gpt-stale"]
    assert result.from_cache is True


def test_load_dynamic_models_empty_when_no_cache_and_fetch_fails(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(sync, "_fetch_remote", lambda timeout=30.0: (None, "https://fake"))
    result = sync.load_dynamic_models(cache_path=tmp_path / "cache.json")
    assert result.provider_models == {}
    assert result.model_capabilities == {}


# ============================================================
# get_merged_provider_models
# ============================================================
def test_get_merged_provider_models_deduplicates_and_keeps_static_first(monkeypatch):
    dynamic = sync.DynamicModelsResult(
        provider_models={
            "DeepSeek": ["deepseek-flash", "deepseek-chat", "deepseek-v4-flash", "deepseek-new"],
        },
        model_capabilities={},
        from_cache=False,
        fetched_at=None,
    )
    monkeypatch.setattr(sync, "get_dynamic_models", lambda: dynamic)
    from plugins.foundation.constants import get_merged_provider_models
    from plugins.conversation_engine.registries.provider_registry import ProviderRegistry

    # 静态模型来自 providers 插件（DeepSeek 插件注册表）
    static_models = ProviderRegistry.get_instance().provider_models()["DeepSeek"]

    merged = get_merged_provider_models()
    merged_models = merged["DeepSeek"]
    # 静态模型在前
    assert merged_models[0] == static_models[0]
    # 静态和动态的正式 ID 只保留一次，旧名称不能被动态目录重新加回。
    assert merged_models.count("deepseek-flash") == 1
    assert "deepseek-chat" not in merged_models
    assert "deepseek-v4-flash" not in merged_models
    assert "deepseek-new" in merged_models
    # 静态模型顺序不变
    assert merged_models[: len(static_models)] == static_models


def test_get_merged_provider_models_fallback_on_sync_exception(monkeypatch):
    def _raise():
        raise RuntimeError("sync broken")

    monkeypatch.setattr(sync, "get_dynamic_models", _raise)
    from plugins.foundation.constants import get_merged_provider_models
    from plugins.conversation_engine.registries.provider_registry import ProviderRegistry

    merged = get_merged_provider_models()
    # 回退到 providers 插件声明的模型（不再有常量 PROVIDER_MODELS）
    assert merged == ProviderRegistry.get_instance().provider_models()


# ============================================================
# get_dynamic_models（主线程安全：永不发网络）+ refresh_dynamic_models_async
# ============================================================
@pytest.fixture(autouse=True)
def _clean_memory_cache():
    """清理模块级内存缓存与 in-flight 标记，避免测试间互相污染。"""
    sync.clear_memory_cache()
    with sync._REFRESH_LOCK:
        sync._REFRESH_INFLIGHT = None
    yield
    sync.clear_memory_cache()
    with sync._REFRESH_LOCK:
        sync._REFRESH_INFLIGHT = None


def test_get_dynamic_models_never_fetches_network(monkeypatch, tmp_path: Path):
    """get_dynamic_models 在缓存缺失/过期时也绝不发网络请求（主线程安全）。"""
    fetch_called = []

    def _fake_fetch():
        fetch_called.append(True)
        raise AssertionError("get_dynamic_models 不应发起网络")

    monkeypatch.setattr(sync, "_fetch_remote", _fake_fetch)
    # 无缓存文件 + 内存缓存为空 → get_dynamic_models 应返回空而非触发网络
    monkeypatch.setattr(sync, "_get_cache_path", lambda: tmp_path / "none.json")
    result = sync.get_dynamic_models()
    assert fetch_called == []
    assert result.provider_models == {}
    assert result.model_capabilities == {}


def test_get_dynamic_models_reads_valid_file_cache(monkeypatch, tmp_path: Path):
    """内存缓存为空但文件缓存有效时，get_dynamic_models 读文件并填充内存缓存。"""
    cache = {
        "_cached_at": time.time(),
        "_schema_version": sync.CACHE_SCHEMA_VERSION,
        "_content_version": sync.CACHE_CONTENT_VERSION,
        "provider_models": {"OpenAI": ["gpt-file-cached"]},
        "model_capabilities": {"gpt-file-cached": {"context_limit": 123}},
    }
    path = tmp_path / "cache.json"
    sync._save_cache(cache, path)
    monkeypatch.setattr(sync, "_get_cache_path", lambda: path)
    monkeypatch.setattr(sync, "_fetch_remote", lambda: (_ for _ in ()).throw(AssertionError("不应网络")))

    result = sync.get_dynamic_models()
    assert result.provider_models["OpenAI"] == ["gpt-file-cached"]
    # 第二次调用命中内存缓存，不再读文件
    monkeypatch.setattr(sync, "_load_cache", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("不应读文件")))
    result2 = sync.get_dynamic_models()
    assert result2.provider_models["OpenAI"] == ["gpt-file-cached"]


def test_refresh_dynamic_models_async_fills_memory_cache(monkeypatch, tmp_path: Path):
    """后台刷新成功后自动填充 get_dynamic_models 的内存缓存（至少有一次成功结果）。"""
    remote_data = {
        "openai": {
            "models": {
                "gpt-refreshed": {
                    "modalities": {"input": ["text"], "output": ["text"]},
                    "limit": {"context": 128000},
                    "reasoning": False,
                }
            }
        }
    }
    monkeypatch.setattr(sync, "_get_models_dev_map", lambda: {"OpenAI": "openai"})
    monkeypatch.setattr(sync, "_fetch_url", lambda url, timeout: json.dumps(remote_data).encode())
    monkeypatch.setattr(sync, "_get_cache_path", lambda: tmp_path / "cache.json")

    done = threading.Event()
    seen = {}

    def _on_done(result):
        seen["result"] = result
        done.set()

    started = sync.refresh_dynamic_models_async(on_done=_on_done)
    assert started is True
    assert done.wait(timeout=5), "后台刷新未在 5s 内完成"
    # on_done 收到成功结果
    assert "gpt-refreshed" in seen["result"].provider_models["OpenAI"]
    # 内存缓存已填充：后续 get_dynamic_models 直接命中
    assert "gpt-refreshed" in sync.get_dynamic_models().provider_models["OpenAI"]


def test_load_dynamic_models_empty_parse_keeps_old_cache(monkeypatch, tmp_path: Path):
    """远程拉取成功但解析结果为空（如 providers 插件未就绪）→ 不得覆盖旧缓存。

    曾发事故：启动早期 ProviderRegistry 未 warmup，models_dev_map() 返回空，
    空解析结果带着最新版本号覆盖缓存 → 24h 内费用信息全无且重启无效。
    """
    cache_path = tmp_path / "cache.json"
    good_caps = {
        "gpt-test": {
            "context_limit": 128000,
            "supports_thinking": False,
            "source": "models.dev",
            "cost": {"input": 1.0, "output": 2.0},
        }
    }
    old_cache = {
        "_cached_at": time.time() - 25 * 3600,  # 过期，触发重拉
        "_url": "old",
        "_schema_version": sync.CACHE_SCHEMA_VERSION,
        "_content_version": sync.CACHE_CONTENT_VERSION,
        "provider_models": {"OpenAI": ["gpt-test"]},
        "model_capabilities": good_caps,
        "model_capabilities_partitioned": {"openai": good_caps},
    }
    cache_path.write_text(json.dumps(old_cache), encoding="utf-8")

    remote_data = {"openai": {"models": {"gpt-x": {"limit": {"context": 8000}}}}}
    monkeypatch.setattr(sync, "_fetch_url", lambda url, timeout: json.dumps(remote_data).encode())
    # 模拟启动早期：providers 插件未加载 → 映射为空 → 解析产出全空
    monkeypatch.setattr(sync, "_get_models_dev_map", lambda: {})

    result = sync.load_dynamic_models(cache_path=cache_path)

    # 缓存文件未被空结果覆盖
    after = json.loads(cache_path.read_text(encoding="utf-8"))
    assert after["model_capabilities"] == good_caps
    assert after["provider_models"] == {"OpenAI": ["gpt-test"]}
    # 返回旧缓存内容
    assert result.from_cache is True
    assert result.model_capabilities == good_caps


def test_models_dev_map_ensures_loaded():
    """models_dev_map 必须兜底 ensure_loaded（曾因缺失导致空映射写空缓存）。

    与同注册表 get/names/all/family_capabilities 等读路径行为保持一致。
    """
    from plugins.conversation_engine.registries.provider_registry import ProviderRegistry

    mapping = ProviderRegistry.get_instance().models_dev_map()
    assert len(mapping) > 0, "ensure_loaded 兜底后映射不应为空"
    assert any(v == "deepseek" for v in mapping.values())


def test_refresh_dynamic_models_async_singleton_dedup(monkeypatch, tmp_path: Path):
    """并发触发多次后台刷新只发一路网络请求（单飞去重）。"""
    call_count = []

    def _slow_fetch():
        call_count.append(True)
        time.sleep(0.3)
        return None, "https://fake"

    monkeypatch.setattr(sync, "_fetch_remote", _slow_fetch)
    monkeypatch.setattr(sync, "_get_cache_path", lambda: tmp_path / "cache.json")

    started1 = sync.refresh_dynamic_models_async()
    started2 = sync.refresh_dynamic_models_async()  # in-flight 期间 → 忽略
    assert started1 is True
    assert started2 is False
    # 等第一个完成，确认只发了一路网络
    time.sleep(0.8)
    assert len(call_count) == 1
    with sync._REFRESH_LOCK:
        assert sync._REFRESH_INFLIGHT is None  # in-flight 已清理
    # 完成后可再次触发
    started3 = sync.refresh_dynamic_models_async()
    assert started3 is True
    # 等第三次完成，避免后台线程在 teardown 清理状态时仍在运行
    time.sleep(0.8)


def test_window_joins_startup_refresh_and_receives_same_catalog(monkeypatch):
    started, resume, done = threading.Event(), threading.Event(), threading.Event()
    result = sync.DynamicModelsResult({"provider": ["test"]}, {})
    received = []

    def load(**kwargs):
        started.set()
        assert resume.wait(5)
        return result

    def broken_callback(data):
        raise RuntimeError("window closed")

    def notify(data):
        received.append(data)
        done.set()

    monkeypatch.setattr(sync, "load_dynamic_models", load)
    assert not sync.join_pending_refresh(notify)
    assert sync.refresh_dynamic_models_async(on_done=broken_callback)
    try:
        assert started.wait(5)
        assert not sync.refresh_dynamic_models_async(force=True, on_done=received.append)
        assert sync.join_pending_refresh(received.append)
        assert not sync.refresh_dynamic_models_async(on_done=notify, join_if_busy=True)
    finally:
        resume.set()
    assert done.wait(5)
    assert received == [result, result]
    assert sync.get_dynamic_models() is received[0] is received[1] is result
    assert sync._REFRESH_INFLIGHT is None


def test_failed_thread_start_permits_retry(monkeypatch):
    def fail(_thread):
        raise RuntimeError("cannot start thread")

    monkeypatch.setattr(threading.Thread, "start", fail)
    with pytest.raises(RuntimeError, match="cannot start"):
        sync.refresh_dynamic_models_async()
    assert sync._REFRESH_INFLIGHT is None


def test_cache_sharing_keeps_provider_overrides_independent(tmp_path):
    path = tmp_path / "cache.json"
    shared = {"context_limit": 1024, "cost": {"input": 1.0}}
    other = {"context_limit": 512}
    cache = {
        "model_capabilities": {"one": shared, "both": shared, "different": other},
        "model_capabilities_partitioned": {
            "first": {"one": shared, "both": shared, "different": shared},
            "second": {"both": other},
        },
    }
    sync._save_cache(cache, path)
    loaded = sync._load_cache(path)
    assert loaded == cache
    flat = loaded["model_capabilities"]
    first = loaded["model_capabilities_partitioned"]["first"]
    assert flat["one"] is first["one"]
    assert flat["both"] is not first["both"]
    assert flat["different"] == other
