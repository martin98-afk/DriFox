# -*- coding: utf-8 -*-
"""
服务商插件 — Moonshot AI (China)

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=moonshotai-cn）。
"""

from app.plugins.registries.provider_registry import ProviderDef, make_bearer_balance_fetcher


def register(registry):
    """注册 Moonshot AI (China) 服务商定义"""
    registry.register(
        ProviderDef(
            name="Moonshot AI (China)",
            icon="moonshot",
            api_url="https://api.moonshot.cn/v1",
            auth_type="bearer",
            default_model="kimi-k3.1-pro-highspeed",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://platform.moonshot.cn/console/api-keys",
            models=[
                "kimi-k3.1-pro-highspeed",
                "kimi-k3.1-pro",
                "kimi-k3",
                "kimi-k2.7-code-highspeed",
                "kimi-k2.7-code",
                "kimi-k2.6",
            ],
            models_dev_id="moonshotai-cn",
            family="moonshot_cn",
            balance_fetcher=make_bearer_balance_fetcher(
                url="https://api.moonshot.cn/v1/users/me/balance",
                balance_key="available_balance",
                currency="¥",
            ),
        )
    )
