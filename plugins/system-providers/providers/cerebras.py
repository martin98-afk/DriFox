# -*- coding: utf-8 -*-
"""
服务商插件 — Cerebras

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=cerebras）。
"""

from app.plugins.registries.provider_registry import ProviderDef


def register(registry):
    """注册 Cerebras 服务商定义"""
    registry.register(
        ProviderDef(
            name="Cerebras",
            icon="cerebras",
            api_url="https://api.cerebras.ai/v1",
            auth_type="bearer",
            default_model="inkling-2-small",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://cloud.cerebras.ai/",
            models=[
                "inkling-2-small",
                "qwen-3.8-27b",
                "gpt-oss-120b",
            ],
            models_dev_id="cerebras",
            family="cerebras",
        )
    )
