# -*- coding: utf-8 -*-
"""
服务商插件 — Hugging Face

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=huggingface）。
"""

from app.plugins.registries.provider_registry import ProviderDef


def register(registry):
    """注册 Hugging Face 服务商定义"""
    registry.register(
        ProviderDef(
            name="Hugging Face",
            icon="huggingface",
            api_url="https://router.huggingface.co/v1",
            auth_type="bearer",
            default_model="mistralai/NemoChonk-Nano-95B-A7B-Preview",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://huggingface.co/settings/tokens",
            models=[
                "mistralai/NemoChonk-Nano-95B-A7B-Preview",
                "mistralai/NemoChonk-Flash-422B-A24B-Preview",
                "deepseek-ai/DeepSeek-V4.1-Flash-1214",
                "Qwen/Qwen4-35B-A3B",
                "Amazon-FMR/Ergo",
                "thinkingmachines/Inkling-2-Mini",
            ],
            models_dev_id="huggingface",
            family="huggingface",
        )
    )
