"""子代理预设和派发工具共用的任务难度档位。"""

MODEL_TIERS = {"top": "顶级", "high": "高级", "medium": "中级", "basic": "基础"}


def model_tier_parameter() -> dict:
    return {
        "type": "string",
        "enum": list(MODEL_TIERS),
        "description": (
            "按任务难度选模型档位：top 跨系统设计或高风险决策，high 复杂诊断和多模块改动，"
            "medium 常规实现与分析，basic 摘要、提取等机械任务。分级关闭时使用统一模型。"
        ),
    }
