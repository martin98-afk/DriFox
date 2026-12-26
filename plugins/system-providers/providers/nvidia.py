# -*- coding: utf-8 -*-
"""
服务商插件 — NVIDIA

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=nvidia）。
"""

from app.plugins.registries.provider_registry import ProviderDef


def register(registry):
    """注册 NVIDIA 服务商定义"""
    registry.register(
        ProviderDef(
            name="NVIDIA",
            icon="nvidia",
            api_url="https://integrate.api.nvidia.com/v1",
            auth_type="bearer",
            default_model="qwen/qwen4-35b-a3b",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://build.nvidia.com/",
            models=[
                "qwen/qwen4-35b-a3b",
                "thinkingmachines/inkling-2-mini",
                "thinkingmachines/inkling-2-small",
                "nvidia/nemotron-3.5-bolt-e4b",
                "moonshotai/kimi-k3.1-pro",
                "minimaxai/minimax-m3.1-flash",
            ],
            models_dev_id="nvidia",
            family="nvidia",
        )
    )
