"""AI 接管入口。授权与写操作均由宿主在主线程复核。"""

import json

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


def _configure(tool_ctx, **kwargs):
    key = "service.qt_frontend:desktop_configure"
    pool = tool_ctx.get("capabilities") or {}
    denied = set(tool_ctx.get("denied_tools") or ())
    if tool_ctx.get("is_subagent_call") or denied.intersection({"manage_settings", "manage_capabilities", "drifox_settings"}):
        return ToolResult(False, error="当前角色不可调整桌面设置。")
    if key not in pool:
        return ToolResult(False, error="当前会话没有桌面设置服务。")
    try:
        data = pool[key](session=tool_ctx.get("session_id") or "", action="set", params=kwargs)
    except (ValueError, PermissionError, TimeoutError, RuntimeError) as exc:
        return ToolResult(False, error=str(exc))
    except Exception as exc:
        return ToolResult(False, error=f"设置操作未确认，请重新查询当前值（{type(exc).__name__}）")
    return ToolResult(True, content=json.dumps(data, ensure_ascii=False), data=data)


def _register_settings(registry):
    scalar = {"anyOf": [{"type": "boolean"}, {"type": "integer"}, {"type": "string", "minLength": 0}]}
    description = (
        "按用户要求修改软件设置或插件配置。先用 drifox_settings 查准确 key，expected 传当前值，"
        "value 传新值，数值用整数，开关用布尔值，恢复默认传返回的 default。每次只改一项，插件须传 plugin。冲突时停止核对，勿强行覆盖。"
    )
    params = {
        "type": "object",
        "properties": {
            "plugin": {"type": "string", "description": "仅改插件配置时填写准确插件 ID"},
            "key": {"type": "string", "description": "设置项标识"},
            "expected": scalar,
            "value": scalar,
        },
        "required": ["key", "expected", "value"],
        "additionalProperties": False,
    }
    fn = {"name": "manage_settings", "description": description, "parameters": params}
    registry.register(
        "manage_settings", {"type": "function", "function": fn}, impl=_configure, danger="dangerous", icon="工具",
        cn_name="修改软件设置与插件配置", group="能力管理", description=description,
        metadata={"legacy_services": (), "permission_arg": "key", "discovery_terms": [
            "切换深色模式", "调整聊天宽度", "关闭通知", "调整字体大小", "更换通知声音", "修改插件参数",
        ]},
    )


def register(registry):
    # 未授权时不进注册表，搜索、别名、中转和不同助手档位都看不到。
    read = caps_for("config.read", plugin="capability-manager", surface="ui")
    if not callable(read) or read("ai_capability_management", False) is not True:
        return
    _register_settings(registry)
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
