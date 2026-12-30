# -*- coding: utf-8 -*-
"""
服务商插件 — Anthropic

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=anthropic）。
"""

from drifox_zero.sdk import ProviderDef


_ANTHROPIC_VERSION = "2023-06-01"


def _fetch_models(config):
    """模型列表获取钩子：GET {base}/v1/models（原生 x-api-key + anthropic-version）。

    内置 fetch_provider_models 只在 auth_type=bearer 时带 Authorization，
    anthropic 认证方式不带任何鉴权头 → 官方 /v1/models 必 401，故走本钩子。
    """
    import requests

    api_url = str((config or {}).get("API_URL", "") or "").strip().rstrip("/")
    api_key = str((config or {}).get("API_KEY", "") or "").strip()
    if not api_url or not api_key:
        return []
    url = f"{api_url}/models" if api_url.endswith("/v1") else f"{api_url}/v1/models"
    headers = {
        "x-api-key": api_key,
        "Authorization": f"Bearer {api_key}",
        "anthropic-version": _ANTHROPIC_VERSION,
        "Accept": "application/json",
    }
    try:
        resp = requests.get(url, headers=headers, params={"limit": 100}, timeout=10)
        if resp.status_code != 200:
            return []
        data = resp.json()
    except Exception:
        return []
    rows = data.get("data") if isinstance(data, dict) else None
    return [str(r["id"]) for r in (rows or []) if isinstance(r, dict) and r.get("id")]


def register(pool):
    """注册 Anthropic 服务商定义"""
    pool["model.provider.register"](
        ProviderDef(
            name="Anthropic",
            icon="anthropic",
            api_url="https://api.anthropic.com",
            auth_type="anthropic",
            default_model="claude-fable-5-2",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://console.anthropic.com/settings/keys",
            models=[
                "claude-fable-5-2",
                "claude-haiku-5-5",
                "claude-sonnet-5-5",
                "claude-opus-5-5",
                "claude-fable-5-1",
                "claude-opus-5-6",
                "claude-sonnet-5-6",
            ],
            models_dev_id="anthropic",
            family="anthropic",
            capabilities={"models_hook": _fetch_models},
        )
    )
