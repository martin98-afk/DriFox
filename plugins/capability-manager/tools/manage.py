"""AI 接管入口。授权与写操作均由宿主在主线程复核。"""

from drifox_zero.sdk import ToolResult, caps_for

_SCHEMA = {
    "type": "function",
    "function": {
        "name": "manage_capabilities",
        "description": (
            "DriFox AI 接管，管理常用技能、常驻工具和钩子。用户要加提醒或钩子时直接调用本工具 save，自动创建全局配置并热加载。"
            "无需查项目、目录、源码或手写文件。结束时提醒用 kind=hook,event=Stop,name=英文短名,body=提醒指令。"
            "修改时 list 查 ID，再 save、check 试匹配。可 enable/disable、remove 自有提示钩子。"
            "脚本、HTTP、用户规则只提交草稿。常用技能用 kind=skill，常驻工具用 kind=tool。"
            "list 查常用技能可用 name 精确筛选。pin 加入，unpin 只移出 AI 添加的项，新对话生效。MCP 用 mcp_manage。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "pin", "unpin", "enable", "disable", "save", "check", "remove"],
                },
                "kind": {"type": "string", "enum": ["tool", "skill", "hook"]},
                "name": {"type": "string", "description": "工具或技能名，钩子用稳定的英文短名或已有 ID"},
                "event": {
                    "type": "string",
                    "description": "Stop 正常结束，SessionStart 开始，UserPromptSubmit 提交，PreToolUse/PostToolUse 工具前后",
                },
                "hook_type": {"type": "string", "enum": ["prompt", "command", "python", "http"]},
                "matcher": {"type": "string", "description": "工具名如 Edit。Stop 默认 completed，仅正常结束"},
                "body": {"type": "string", "description": "钩子正文，save 必填"},
                "page": {"type": "integer", "minimum": 1},
                "sample": {"type": "string", "description": "check 时提供工具名、消息或会话状态，仅试匹配"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
}


def _impl(tool_ctx, **kwargs):
    pool = (tool_ctx or {}).get("capabilities") or {}
    key = "capability.manage"
    service = pool[key] if key in pool else None
    if not callable(service):
        return ToolResult(False, error="当前环境不提供能力接管。")
    return service(kwargs, denied=tool_ctx.get("denied_tools") or ())


def register(registry):
    # 未授权时不进注册表，搜索、别名、中转和不同助手档位都看不到。
    read = caps_for("config.read", plugin="capability-manager", surface="ui")
    if not callable(read) or read("ai_capability_management", False) is not True:
        return
    registry.register(
        "manage_capabilities",
        _SCHEMA,
        impl=_impl,
        danger="dangerous",
        icon="工具",
        cn_name="AI 接管",
        group="能力管理",
        description="把技能设为常用、取消收藏、固定常驻工具、管理自动化钩子和每轮结束提醒",
        aliases=["ManageCapabilities"],
        metadata={"permission_arg": "action"},
    )
