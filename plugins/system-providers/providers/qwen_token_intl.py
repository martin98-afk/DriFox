# -*- coding: utf-8 -*-
"""
服务商插件 — Qwen Token Plan (International)

数据全部由本插件声明（万物为插件）：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力。
预置端点来自 codefox 命名端点预设（vendorKey=alibaba-token-plan）。
"""

from app.plugins.registries.provider_registry import ProviderDef


def register(registry):
    """注册 Qwen Token Plan (International) 服务商定义"""
    registry.register(
        ProviderDef(
            name="Qwen Token Plan (International)",
            icon="qwen-token",
            api_url="https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1",
            auth_type="bearer",
            default_model="deepseek-v4.1-flash-1214",
            default_params={
                "温度": 0.7,
                "最大Token": 200000,
            },
            register_url="https://bailian.console.aliyun.com/",
            models=[
                "deepseek-v4.1-flash-1214",
                "glm-5.4",
                "qwen4-max",
                "kimi-k3.1-pro",
                "deepseek-v4.1-flash-1017",
                "deepseek-v4.1-flash",
            ],
            models_dev_id="alibaba-token-plan",
            family="qwen_token_intl",
            capabilities={"list_group": "Coding Plan"},
        )
    )
