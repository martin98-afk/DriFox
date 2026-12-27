# -*- coding: utf-8 -*-
"""新增余额 / 套餐用量 fetcher 的解析与注册测试。

覆盖：OpenRouter 余额、Moonshot 余额、Vercel credits、Kimi usages（新旧两形状）、
StepFun Step Plan、Xiaomi Token Plan、Anthropic OAuth usage、Codex wham/usage、
MiniMax coding plan remains。全部打桩网络，不发真实请求。
"""

import importlib.util
from pathlib import Path

import pytest

_PROVIDERS_DIR = Path(__file__).resolve().parents[2] / "plugins" / "system-providers" / "providers"


def _load_module(name="usage_fetchers"):
    path = _PROVIDERS_DIR / "_usage_fetchers.py"
    spec = importlib.util.spec_from_file_location(f"_test_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def uf():
    return _load_module()


# ── Kimi usages ──────────────────────────────────────────────────


def test_kimi_usages_new_ratio_shape(uf):
    data = {
        "usages": {
            "limit_5h": {"used_ratio": 0.25, "reset_time": "2099-01-01T00:00:00Z"},
            "limit_7d": {"used_ratio": 0.5, "reset_time": "2099-01-05T00:00:00Z"},
            "limit_month_total": {"used_ratio": 0.1, "reset_time": "2099-02-01T00:00:00Z"},
        }
    }
    out = uf.parse_kimi_usages(data)
    assert out["rolling"]["percent"] == 25
    assert out["weekly"]["percent"] == 50
    assert out["monthly"]["percent"] == 10
    assert out["rolling"]["reset_sec"] > 0


def test_kimi_usages_legacy_count_shape(uf):
    data = {
        "usage": {"limit": "2048", "used": "214", "resetTime": "2099-01-09T00:00:00Z"},
        "limits": [
            {
                "window": {"duration": 300, "timeUnit": "TIME_UNIT_MINUTE"},
                "detail": {"limit": "200", "used": "139", "resetTime": "2099-01-06T00:00:00Z"},
            }
        ],
    }
    out = uf.parse_kimi_usages(data)
    assert out["rolling"]["percent"] == 70  # 139/200
    assert out["weekly"]["percent"] == 10  # 214/2048
    assert out["monthly"] is None


def test_kimi_usages_ratio_clamped(uf):
    out = uf.parse_kimi_usages({"usages": {"limit_5h": {"used_ratio": 1.7}}})
    assert out["rolling"]["percent"] == 100


def test_kimi_usages_empty_returns_none(uf):
    assert uf.parse_kimi_usages({}) is None
    assert uf.parse_kimi_usages(None) is None


# ── StepFun Step Plan ────────────────────────────────────────────


def test_stepfun_usage_credit_buckets(uf):
    data = {
        "schema_version": 1,
        "plan": {"subscription": {"expires_at_ms": 1769875200000}},
        "quota": {
            "credit_buckets": [
                {
                    "type": "subscription",
                    "total": "1600000000",
                    "remaining": "983000000",
                    "used_percent": 38.5625,
                    "resets_at_ms": None,
                    "expires_at_ms": 1769875200000,
                }
            ]
        },
    }
    out = uf.parse_stepfun_usage(data, now_ms=1767196800000)
    assert out["rolling"] is None and out["weekly"] is None
    assert out["monthly"]["percent"] == 39  # 38.5625 四舍五入
    assert out["monthly"]["reset_sec"] == int((1769875200000 - 1767196800000) / 1000)


def test_stepfun_usage_uses_used_percent_fallback(uf):
    data = {"quota": {"credit_buckets": [{"used_percent": 42.0}]}}
    out = uf.parse_stepfun_usage(data, now_ms=0)
    assert out["monthly"]["percent"] == 42


def test_stepfun_usage_no_buckets_returns_none(uf):
    assert uf.parse_stepfun_usage({"quota": {"credit_buckets": []}}) is None


# ── Xiaomi Token Plan ────────────────────────────────────────────


def test_xiaomi_token_plan_parses_credits(uf):
    data = {
        "object": "token_plan",
        "plan_code": "pro",
        "quota": {"total_credits": 1000, "used_credits": 250, "remaining_credits": 750},
        "period": {"start_at": "2026-12-01 00:00:00", "end_at": "2099-01-01 00:00:00"},
    }
    out = uf.parse_xiaomi_token_plan(data)
    assert out["monthly"]["percent"] == 25
    assert out["monthly"]["reset_sec"] > 0


def test_xiaomi_token_plan_rejects_wrong_object(uf):
    assert uf.parse_xiaomi_token_plan({"object": "other"}) is None
    assert uf.parse_xiaomi_token_plan({"object": "token_plan", "quota": {"total_credits": 0}}) is None


# ── Anthropic OAuth usage ────────────────────────────────────────


def test_anthropic_oauth_usage_windows(uf):
    data = {
        "five_hour": {"utilization": 4.0, "resets_at": "2099-01-01T00:00:00Z"},
        "seven_day": {"utilization": 12.5, "resets_at": "2099-01-05T00:00:00Z"},
    }
    out = uf.parse_anthropic_oauth_usage(data)
    assert out["rolling"]["percent"] == 4  # 1.0 是 1%，不按 0-1 小数放大
    assert out["weekly"]["percent"] == 13  # 12.5 四舍五入
    assert out["monthly"] is None


def test_anthropic_oauth_usage_null_windows(uf):
    assert uf.parse_anthropic_oauth_usage({"five_hour": None, "seven_day": None}) is None


# ── Codex wham/usage ─────────────────────────────────────────────


def test_codex_wham_usage_windows(uf):
    data = {
        "plan_type": "plus",
        "rate_limit": {
            "primary_window": {"used_percent": 30, "reset_at": 2000000000, "limit_window_seconds": 18000},
            "secondary_window": {"used_percent": 70, "reset_at": 2000003600, "limit_window_seconds": 604800},
        },
    }
    out = uf.parse_codex_wham_usage(data, now_sec=1999999000)
    assert out["rolling"]["percent"] == 30
    assert out["rolling"]["reset_sec"] == 1000
    assert out["rolling"]["reset_at"] == 2000000000
    assert out["weekly"]["percent"] == 70
    assert out["weekly"]["reset_at"] == 2000003600
    assert out["monthly"] is None


def test_codex_wham_usage_null_secondary(uf):
    data = {"rate_limit": {"primary_window": {"used_percent": 5, "reset_at": 0}}}
    out = uf.parse_codex_wham_usage(data, now_sec=0)
    assert out["rolling"] == {"percent": 5, "reset_sec": 0}
    assert out["weekly"] is None


def test_codex_wham_usage_pro_primary_is_weekly(uf):
    """Pro 账号：primary_window 就是 7 天窗口（limit_window_seconds=604800）。

    回归：按字段名硬编码 primary→rolling 会把周额度显示成 5 小时用量。
    """
    data = {
        "plan_type": "pro",
        "rate_limit": {
            "primary_window": {"used_percent": 28, "reset_at": 2000003600, "limit_window_seconds": 604800},
            "secondary_window": {"used_percent": 12, "reset_at": 2000001000, "limit_window_seconds": 18000},
        },
    }
    out = uf.parse_codex_wham_usage(data, now_sec=1999999000)
    assert out["weekly"]["percent"] == 28
    assert out["weekly"]["reset_sec"] == 4600
    assert out["rolling"]["percent"] == 12
    assert out["rolling"]["reset_sec"] == 2000


def test_codex_wham_usage_pro_weekly_only(uf):
    data = {
        "rate_limit": {
            "primary_window": {"used_percent": 28, "reset_at": 2000003600, "limit_window_seconds": 604800}
        }
    }
    out = uf.parse_codex_wham_usage(data, now_sec=1999999000)
    assert out["weekly"]["percent"] == 28
    assert out["rolling"] is None


# ── OpenRouter / Vercel / MiniMax 余额 ─────────────────────────────


def test_openrouter_credits_balance(uf, monkeypatch):
    monkeypatch.setattr(
        uf, "http_json", lambda url, **kw: (200, {"data": {"total_credits": 10.5, "total_usage": 3.2}})
    )
    out = uf.fetch_openrouter_credits({"API_KEY": "k"})
    assert out == {"balance": 7.3, "currency": "$"}


def test_openrouter_credits_requires_key(uf):
    assert uf.fetch_openrouter_credits({}) is None


def test_vercel_credits_balance(uf, monkeypatch):
    monkeypatch.setattr(uf, "http_json", lambda url, **kw: (200, {"balance": "12.50", "total_used": "3"}))
    out = uf.fetch_vercel_credits({"API_KEY": "k", "API_URL": "https://ai-gateway.vercel.sh/v1"})
    assert out == {"balance": 12.5, "currency": "$"}


def test_vercel_credits_403_hint(uf, monkeypatch):
    monkeypatch.setattr(uf, "http_json", lambda url, **kw: (403, None))
    out = uf.fetch_vercel_credits({"API_KEY": "k"})
    assert out["hide"] is True
    assert "团队级" in out["tooltip"]


def test_minimax_coding_plan_parses_general(uf, monkeypatch):
    monkeypatch.setattr(
        uf,
        "http_json",
        lambda url, **kw: (
            200,
            {
                "base_resp": {"status_code": 0},
                "model_remains": [
                    {
                        "model_name": "general",
                        "current_interval_status": 1,
                        "current_interval_remaining_percent": 40,
                        "remains_time": 3600_000,
                        "current_weekly_status": 1,
                        "current_weekly_remaining_percent": 90,
                        "weekly_remains_time": 86400_000,
                    }
                ],
            },
        ),
    )
    out = uf.fetch_minimax_coding_plan({"API_KEY": "k", "API_URL": "https://api.minimaxi.com/v1"})
    assert out["rolling"] == {"percent": 60, "reset_sec": 3600}
    assert out["weekly"] == {"percent": 10, "reset_sec": 86400}


# ── 注册面：新挂的 fetcher 都在 ───────────────────────────────────


def test_new_providers_expose_expected_fetchers():
    from plugins.conversation_engine.loaders.provider_loader import load_providers
    from plugins.conversation_engine.registries.provider_registry import ProviderRegistry

    reg = ProviderRegistry()
    load_providers(registry=reg)
    for name in (
        "OpenRouter",
        "OpenRouter (OAuth)",
        "Moonshot AI (China)",
        "Moonshot AI (International)",
        "Vercel AI Gateway",
    ):
        assert reg.get(name).balance_fetcher is not None, name
    for name in (
        "Kimi For Coding",
        "Kimi For Coding (OAuth)",
        "StepFun Plan",
        "Xiaomi Token Plan (China)",
        "Xiaomi Token Plan (Europe)",
        "Xiaomi Token Plan (Singapore)",
        "MiniMax (Anthropic)",
        "MiniMax (OpenAI)",
        "MiniMax (International)",
        "Anthropic (OAuth)",
        "OpenAI Codex (OAuth)",
    ):
        assert reg.get(name).coding_plan_fetcher is not None, name
