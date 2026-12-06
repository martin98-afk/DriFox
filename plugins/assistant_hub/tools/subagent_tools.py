"""助手中心提供可复用的子代理预设。"""

import sys

from app.plugins.contracts.subagent import MODEL_TIERS, model_profile_parameter
from app.plugins.sdk import ToolResult


_CREATE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "subagent_create",
        "description": (
            "创建一个可复用的子代理。会落盘保存，之后可以反复派发、续聊，"
            "也会出现在助手中心的「子代理」页里供用户管理。\n"
            "只有当一个任务值得长期复用（固定职责、稳定人格或模型）时才建实体；"
            "一次性的调查直接用 subagent 派给已有子代理即可。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "子代理名字，用户可见，如「代码审查员」。"},
                "description": {
                    "type": "string",
                    "description": "对外描述：说明它擅长什么、什么时候该找它。模型据此挑选。",
                },
                "persona": {
                    "type": "string",
                    "description": "人格 id（personas/<id>）。可用 none/butter/hanako/ming/viper/build，留空等于 none。",
                },
                "model_profile": model_profile_parameter(),
                "model": {
                    "type": "string",
                    "description": "模型名或 供应商:模型（如 dashscope:qwen-max）。留空跟随插件设定的「子代理默认模型」。",
                },
                "permission": {
                    "type": "string",
                    "description": "预置权限档：full / coding / readonly / minimal / search / none。默认 readonly。",
                    "enum": ["full", "coding", "readonly", "minimal", "search", "none"],
                },
                "steps": {"type": "integer", "description": "最大轮数，留空用默认策略。"},
            },
            "required": ["name", "description"],
        },
    },
}


def _create_impl(tool_ctx, **kwargs) -> ToolResult:
    mod = sys.modules.get('assistant_hub_manager')
    if mod is None:
        return ToolResult(False, error='助手中心未就绪')
    store, core = mod.AssistantManager.get_instance().subagent_store()
    if store is None:
        return ToolResult(False, error="子代理实体库不可用（助手中心未加载）")

    name = str(kwargs.get("name") or "").strip()
    description = str(kwargs.get("description") or "").strip()
    if not name:
        return ToolResult(False, error="name 必填")
    if not description:
        return ToolResult(False, error="description 必填：模型要靠它决定何时用这个子代理")

    key = kwargs.get("permission") or "readonly"
    if key not in core.PERMISSION_PRESETS:
        return ToolResult(False, error="未知权限档")
    preset = core.PERMISSION_PRESETS[key]
    existing = store.find(name)
    if existing is not None:
        return ToolResult(
            False,
            error=f"已存在同名或同 id 的子代理：{existing.id}。换个名字，或直接用 subagent 派发它。",
        )

    try:
        sa = store.create(
            name=name,
            description=description,
            yuan=str(kwargs.get("persona") or "none").strip() or "none",
            model=str(kwargs.get("model") or "").strip(),
            permission=preset,
            steps=kwargs.get("steps"),
            model_profile=kwargs.get("model_profile") or kwargs.get("model_tier") or "",
        )
    except Exception as e:
        return ToolResult(False, error=f"创建失败: {e}")

    return ToolResult(
        True,
        content=(
            f"已创建子代理 {sa.id}（{sa.name}）。\n"
            f"- 人格：{sa.yuan}\n"
            f"- 模型档案：{sa.model_profile or MODEL_TIERS.get(sa.model_tier, '默认')}\n"
            f"- 模型：{sa.model or '跟随子代理默认模型'}\n"
            f"- 描述：{sa.description}\n"
            "用 subagent(agent=\"" + sa.id + "\", task=\"...\") 派发任务；"
            "用户可在助手中心「子代理」页改头像与权限。"
        ),
    )


def register(registry):
    registry.register("subagent_create", _CREATE_SCHEMA, impl=_create_impl, danger="dangerous",
                      icon="设置-subagent", cn_name="创建子代理预设", group="子代理", description="保存可复用的子代理预设")
