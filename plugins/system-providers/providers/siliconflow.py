# -*- coding: utf-8 -*-
"""
服务商插件 — SiliconFlow (硅基流动)

数据全部由本插件声明：icon / API URL / 默认参数 / 模型列表 /
models.dev 映射 / family 能力 / 余额查询 fetcher。
"""

from drifox_zero.sdk import ProviderDef, make_bearer_balance_fetcher


def register(registry):
    """注册 SiliconFlow (硅基流动) 服务商定义"""
    registry.register(
        ProviderDef(
            name="SiliconFlow (硅基流动)",
            icon="siliconflow",
            api_url="https://api.siliconflow.cn/v1",
            auth_type="bearer",
            default_model="deepseek-ai/DeepSeek-V4-Flash",
            default_params={
                "温度": 0.6,
                "最大Token": 200000,
                "思考预算": "medium",
            },
            register_url="https://cloud.siliconflow.cn/account/ak",
            models=[
                "deepseek-ai/DeepSeek-V4-Flash",
                "deepseek-ai/DeepSeek-V4-Pro",
                "Qwen/Qwen3.6-35B-A3B",
                "Qwen/Qwen3.8-2.4T-A95B",
                "zai-org/GLM-5.3",
                "moonshotai/Kimi-K3",
            ],
            models_dev_id="siliconflow",
            family="siliconflow",
            capabilities={
                "token_ratio": 1.00,  # 本地 token 估算校正系数（除数）；cl100k_base 基线经 OpenCode 验证已准确，统一 1.0；见 token_estimator._MODEL_TOKEN_RATIOS
                "context_limit": 131072,
                "max_output_tokens": 16384,
                "absolute_limit": 65536,
                "supports_vision": False,
                "supports_thinking": True,
                "thinking_param": "thinking_budget",
                "reasoning_effort_param": None,
            },
            balance_fetcher=make_bearer_balance_fetcher(
                url="https://api.siliconflow.cn/v1/user/info",
                balance_key="totalBalance",
                currency="¥",
            ),
        )
    )