# -*- coding: utf-8 -*-
"""
服务商插件 — MiniMax (Anthropic)

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=minimax-cn）。
"""

from app.plugins.registries.provider_registry import ProviderDef


def register(registry):
    """注册 MiniMax (Anthropic) 服务商定义"""
    registry.register(
        ProviderDef(
            name="MiniMax (Anthropic)",
            icon="minimax-anthropic",
            api_url="https://api.minimaxi.com/anthropic/v1",
            preset_urls=[
                "https://api.minimaxi.com/anthropic/v1",
                "https://api.minimax.cn/anthropic/v1",
            ],
            auth_type="anthropic",
            default_model="MiniMax-M4-Highspeed",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://platform.minimaxi.com/user-center/basic-information/interface-key",
            models=[
                "MiniMax-M4-Highspeed",
                "DeepSeek-Flash",
                "MiniMax-M4",
                "MiniMax-M3.1-Flash",
                "MiniMax-M3",
                "MiniMax-M2.7-highspeed",
            ],
            models_dev_id="minimax-cn",
            family="minimax_anthropic",
        )
    )
