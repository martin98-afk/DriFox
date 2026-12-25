"""AI 接管入口。授权与写操作均由宿主在主线程复核。"""

from app.plugins.sdk import ToolResult, caps_for

_SCHEMA = {
    "type": "function",
    "function": {
        "name": "manage_capabilities",
        "description": (
            "DriFox AI 接管。用户要加提醒或钩子时直接调用本工具 save，自动创建全局配置并热加载。"
            "无需查项目、目录、源码或手写文件。结束时提醒用 kind=hook,event=Stop,name=英文短名,body=提醒指令。"
            "修改时 list 查 ID，再 save、check 试匹配。可 enable/disable、remove 自有提示钩子。"
            "脚本、HTTP、用户规则只提交草稿。按需 review 本会话结果，反复有用才 pin，观察效果后可 unpin。"
            "没有新证据就停止。MCP 用 mcp_manage。告知用户变更和范围。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "pin", "unpin", "enable", "disable", "save", "check", "remove", "review"],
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
    return service(kwargs, denied=tool_ctx.get("denied_tools") or (), session_id=tool_ctx.get("session_id") or "")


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
        description="管理常用工具、技能及自动化钩子，可设置每轮结束时提醒",
        aliases=["ManageCapabilities"],
        metadata={"permission_arg": "action"},
    )
