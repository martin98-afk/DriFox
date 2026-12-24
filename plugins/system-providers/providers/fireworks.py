# -*- coding: utf-8 -*-
"""
服务商插件 — Fireworks

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=fireworks-ai）。
"""

from app.plugins.registries.provider_registry import ProviderDef


def register(registry):
    """注册 Fireworks 服务商定义"""
    registry.register(
        ProviderDef(
            name="Fireworks",
            icon="fireworks",
            api_url="https://api.fireworks.ai/inference/v1",
            auth_type="bearer",
            default_model="accounts/fireworks/routers/deepseek-v4p1-flash-1214-us-spot",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://fireworks.ai/account/api-keys",
            models=[
                "accounts/fireworks/routers/deepseek-v4p1-flash-1214-us-spot",
                "accounts/fireworks/routers/deepseek-v4p1-flash-1214-us",
                "accounts/fireworks/routers/deepseek-v4p1-flash-1214-ultrafast",
                "accounts/fireworks/routers/deepseek-v4p1-flash-1214-spot",
                "accounts/fireworks/routers/deepseek-v4p1-flash-1214-flex-spot",
                "accounts/fireworks/routers/deepseek-v4p1-flash-1214-flex",
            ],
            models_dev_id="fireworks-ai",
            family="fireworks",
        )
    )
