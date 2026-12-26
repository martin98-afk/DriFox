"""助手中心提供可复用的子代理预设。"""

import sys

from app.plugins.contracts.subagent import MODEL_TIERS, model_profile_parameter
from app.plugins.sdk import ToolResult


_CREATE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "subagent_create",
        "description": (
            "创建并保存可复用子代理。一次性任务直接用 subagent。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "显示名"},
                "description": {
                    "type": "string",
                    "description": "职责及适用场景",
                },
                "persona": {
                    "type": "string",
                    "description": "人格 ID，默认 none",
                },
                "model_profile": model_profile_parameter(),
                "model": {
                    "type": "string",
                    "description": "模型名或供应商:模型，缺省沿用插件设置",
                },
                "permission": {
                    "type": "string",
                    "description": "权限，默认 readonly",
                    "enum": ["full", "coding", "readonly", "minimal", "search", "none"],
                },
                "steps": {"type": "integer", "description": "最大轮数，缺省沿用策略"},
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

    # 旧调用传入的档位仍走实体库枚举校验，显式档案优先且允许自定义 ID。
    profile = str(kwargs.get("model_profile") or "").strip()
    try:
        sa = store.create(
            name=name,
            description=description,
            yuan=str(kwargs.get("persona") or "none").strip() or "none",
            model=str(kwargs.get("model") or "").strip(),
            permission=preset,
            steps=kwargs.get("steps"),
            model_profile=profile,
            model_tier="" if profile else str(kwargs.get("model_tier") or "").strip(),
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
