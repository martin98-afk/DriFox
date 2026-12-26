# -*- coding: utf-8 -*-
"""
服务商插件 — Vercel AI Gateway

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=vercel）。
"""

from app.plugins.registries.provider_registry import ProviderDef

_USAGE = None


def _usage():
    """按路径显式 compile 加载同目录共用用量/余额解析模块（规避 .pyc mtime 缓存）。"""
    global _USAGE
    if _USAGE is None:
        import importlib.util
        from pathlib import Path

        path = Path(__file__).with_name("_usage_fetchers.py")
        spec = importlib.util.spec_from_file_location("_drifox_usage_fetchers", path)
        mod = importlib.util.module_from_spec(spec)
        exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), mod.__dict__)
        _USAGE = mod
    return _USAGE


def register(registry):
    """注册 Vercel AI Gateway 服务商定义"""
    registry.register(
        ProviderDef(
            name="Vercel AI Gateway",
            icon="vercel",
            api_url="https://ai-gateway.vercel.sh/v1",
            auth_type="bearer",
            default_model="meta/muse-glimmer-1.5",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://vercel.com/dashboard",
            models=[
                "meta/muse-glimmer-1.5",
                "google/gemini-helium",
                "mistral/mistral-5-nano",
                "mistral/mistral-5-flash",
                "quiverai/arrow-2.5-telos",
                "quiverai/arrow-2.5",
            ],
            models_dev_id="vercel",
            family="vercel",
            balance_fetcher=lambda config: _usage().fetch_vercel_credits(config),
        )
    )
