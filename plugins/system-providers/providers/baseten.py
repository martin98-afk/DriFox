# -*- coding: utf-8 -*-
"""
服务商插件 — Baseten

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=baseten）。
"""

from app.plugins.registries.provider_registry import ProviderDef


def register(registry):
    """注册 Baseten 服务商定义"""
    registry.register(
        ProviderDef(
            name="Baseten",
            icon="baseten",
            api_url="https://inference.baseten.co/v1",
            auth_type="bearer",
            default_model="deepseek-ai/DeepSeek-V4.1-Flash-1214-Fast",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://app.baseten.co/settings/keys",
            models=[
                "deepseek-ai/DeepSeek-V4.1-Flash-1214-Fast",
                "deepseek-ai/DeepSeek-V4.1-Flash-1214",
                "zai-org/GLM-5.4",
                "moonshotai/Kimi-K3.1-Pro",
                "deepseek-ai/DeepSeek-V4.1-Flash-1017-Fast",
                "deepseek-ai/DeepSeek-V4.1-Flash-1017",
            ],
            models_dev_id="baseten",
            family="baseten",
        )
    )
