# -*- coding: utf-8 -*-
"""
服务商插件 — Ant Ling

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=无）。

models.dev 快照无此供应商记录，模型列表留空（用户手动填或刷新）。
"""

from app.plugins.registries.provider_registry import ProviderDef


def register(registry):
    """注册 Ant Ling 服务商定义"""
    registry.register(
        ProviderDef(
            name="Ant Ling",
            icon="antling",
            api_url="https://api.ant-ling.com/v1",
            auth_type="bearer",
            default_model="",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            family="antling",
        )
    )
