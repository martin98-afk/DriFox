# -*- coding: utf-8 -*-
"""
服务商插件 — Groq

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=groq）。
"""

from app.plugins.registries.provider_registry import ProviderDef


def register(registry):
    """注册 Groq 服务商定义"""
    registry.register(
        ProviderDef(
            name="Groq",
            icon="groq",
            api_url="https://api.groq.com/openai/v1",
            auth_type="bearer",
            default_model="qwen/qwen3.8-27b",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://console.groq.com/keys",
            models=[
                "qwen/qwen3.8-27b",
                "openai/gpt-oss-20b",
                "openai/gpt-oss-120b",
                "allam-2-7b",
            ],
            models_dev_id="groq",
            family="groq",
        )
    )
