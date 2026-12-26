# -*- coding: utf-8 -*-
"""
服务商插件 — xAI

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=xai）。
"""

from app.plugins.registries.provider_registry import ProviderDef


def register(registry):
    """注册 xAI 服务商定义"""
    registry.register(
        ProviderDef(
            name="xAI",
            icon="xai",
            api_url="https://api.x.ai/v1",
            auth_type="bearer",
            default_model="grok-4.7",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://console.x.ai/",
            models=[
                "grok-4.7",
                "grok-4.6",
                "grok-4.5",
                "grok-4.3",
                "grok-4.20-multi-agent-0309",
                "grok-4.20-0309-reasoning",
            ],
            models_dev_id="xai",
            family="xai",
        )
    )
