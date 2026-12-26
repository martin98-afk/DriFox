# -*- coding: utf-8 -*-
"""
服务商插件 — OpenRouter

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=openrouter）。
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
    """注册 OpenRouter 服务商定义"""
    registry.register(
        ProviderDef(
            name="OpenRouter",
            icon="openrouter",
            api_url="https://openrouter.ai/api/v1",
            auth_type="bearer",
            default_model="prime-intellect/intellect-4:free",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://openrouter.ai/keys",
            models=[
                "prime-intellect/intellect-4:free",
                "prime-intellect/intellect-4",
                "~google/gemini-helium-latest",
                "meta/muse-glimmer-1.5",
                "google/gemini-helium",
                "nex-agi/nex-ic",
            ],
            models_dev_id="openrouter",
            family="openrouter",
            balance_fetcher=_usage().fetch_openrouter_credits,
        )
    )
