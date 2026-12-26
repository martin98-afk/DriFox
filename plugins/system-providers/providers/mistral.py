# -*- coding: utf-8 -*-
"""
服务商插件 — Mistral

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=mistral）。
"""

from app.plugins.registries.provider_registry import ProviderDef


def register(registry):
    """注册 Mistral 服务商定义"""
    registry.register(
        ProviderDef(
            name="Mistral",
            icon="mistral",
            api_url="https://api.mistral.ai/v1",
            auth_type="bearer",
            default_model="mistral-5-nano",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://console.mistral.ai/api-keys",
            models=[
                "mistral-5-nano",
                "mistral-5-flash",
                "zai-glm-5-4",
                "deepseek-v4-1-flash-1017",
                "mistral-large-latest",
                "mistral-large-4",
            ],
            models_dev_id="mistral",
            family="mistral",
        )
    )
