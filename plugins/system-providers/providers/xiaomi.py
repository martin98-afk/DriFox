# -*- coding: utf-8 -*-
"""
服务商插件 — Xiaomi MiMo

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=xiaomi）。
"""

from app.plugins.registries.provider_registry import ProviderDef


def register(registry):
    """注册 Xiaomi MiMo 服务商定义"""
    registry.register(
        ProviderDef(
            name="Xiaomi MiMo",
            icon="xiaomi",
            api_url="https://api.xiaomimimo.com/v1",
            auth_type="bearer",
            default_model="mimo-v2.6-pro-ultraspeed",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            models=[
                "mimo-v2.6-pro-ultraspeed",
                "mimo-v2.6-pro",
                "mimo-v2.6-flash",
            ],
            models_dev_id="xiaomi",
            family="xiaomi",
        )
    )
