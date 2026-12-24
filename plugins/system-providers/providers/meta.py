# -*- coding: utf-8 -*-
"""
服务商插件 — Meta

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=meta）。
"""

from app.plugins.registries.provider_registry import ProviderDef


def register(registry):
    """注册 Meta 服务商定义"""
    registry.register(
        ProviderDef(
            name="Meta",
            icon="meta",
            api_url="https://api.meta.ai/v1",
            auth_type="bearer",
            default_model="muse-ember-1.1",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            models=[
                "muse-ember-1.1",
                "muse-ember-1.0",
                "muse-wonder-1.0",
                "muse-spark-1.3",
                "muse-spark-1.2",
                "muse-spark-1.1",
            ],
            models_dev_id="meta",
            family="meta",
        )
    )
