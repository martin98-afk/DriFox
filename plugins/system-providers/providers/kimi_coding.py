# -*- coding: utf-8 -*-
"""
服务商插件 — Kimi For Coding

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=kimi-code-plan-cn）。
"""

from app.plugins.registries.provider_registry import ProviderDef


def register(registry):
    """注册 Kimi For Coding 服务商定义"""
    registry.register(
        ProviderDef(
            name="Kimi For Coding",
            icon="kimi-coding",
            api_url="https://api.kimi.com/coding/v1",
            auth_type="anthropic",
            default_model="k3.1-pro-highspeed",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://platform.moonshot.cn/console/api-keys",
            models=[
                "k3.1-pro-highspeed",
                "k3.1-pro",
                "kimi-for-coding",
                "k3-256k",
                "k3",
                "kimi-for-coding-highspeed",
            ],
            models_dev_id="kimi-code-plan-cn",
            family="kimi_coding",
            capabilities={"list_group": "Coding Plan"},
        )
    )
