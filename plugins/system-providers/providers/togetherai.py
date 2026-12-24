# -*- coding: utf-8 -*-
"""
服务商插件 — Together AI

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=togetherai）。
"""

from app.plugins.registries.provider_registry import ProviderDef


def register(registry):
    """注册 Together AI 服务商定义"""
    registry.register(
        ProviderDef(
            name="Together AI",
            icon="togetherai",
            api_url="https://api.together.xyz/v1",
            auth_type="bearer",
            default_model="deepseek-ai/DeepSeek-V4.1-Flash-1214-spot",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://api.together.ai/settings/api-keys",
            models=[
                "deepseek-ai/DeepSeek-V4.1-Flash-1214-spot",
                "deepseek-ai/DeepSeek-V4.1-Flash-1214-fast",
                "deepseek-ai/DeepSeek-V4.1-Flash-1214",
                "stepfun-ai/Step-5",
                "thinkingmachines/Inkling-2-Small",
                "tencent/Hy4",
            ],
            models_dev_id="togetherai",
            family="togetherai",
        )
    )
