"""用结构化操作编辑当前桌面。工具入口没有 Qt 依赖。"""

import json

from drifox_zero.sdk import ToolResult, pool_for


def _design(tool_ctx, *, action="inspect", **args):
    pool = pool_for(surface="ui")
    service = "service.desktop-studio:edit"
    if pool is None or service not in pool or tool_ctx.get("is_subagent_call"):
        return ToolResult(False, error="当前调用没有桌面工坊权限")
    try:
        if len(json.dumps(args, allow_nan=False)) > 65536:
            raise ValueError("方案过大")
        result = pool[service]("submit", tool_ctx.get("window_id"), tool_ctx.get("session_id") or "", action, **args)
    except (ValueError, PermissionError, RuntimeError) as exc:
        return ToolResult(False, error=str(exc))
    except Exception as exc:
        return ToolResult(False, error=f"无法应用界面操作（{type(exc).__name__}）")
    return ToolResult(True, content=json.dumps(result, ensure_ascii=False), data=result)


def register(registry):
    description = (
        "定制当前窗口。先 inspect 读取 Qt 控件 ID、类型、位置与 revision，不读聊天正文。"
        "apply 传 revision 和 steps，每批原子应用。例 "
        '[{"op":"add","kind":"label","id":"badge","place":"float","target":"desktop"}]。'
        "add 还支持 row/column/label/button，options.text 为标题、button 需要 options.focus 指向目标。"
        "move 传 id、target 和 place（inside、before、after、float、新容器用 cover 铺满区域，Ctrl+Alt+0 退出）。style 传 target 和 style，"
        "支持 hidden、background、color、width、height、font、spacing、padding、radius、direction。"
        "编辑默认只影响当前运行，只有用户明确要求持久化时才 save。"
    )
    schema = {
        "type": "function",
        "function": {
            "name": "qt_design",
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["inspect", "apply", "undo", "redo", "clear", "save"]},
                    "query": {"type": "string", "description": "按控件 ID 或类型过滤"},
                    "offset": {"type": "integer", "minimum": 0},
                    "revision": {"type": "integer", "description": "除 inspect 外需传上次查询的 revision"},
                    "steps": {"type": "array", "items": {"type": "object"}},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
    }
    registry.register(
        "qt_design",
        schema,
        impl=_design,
        danger="dangerous",
        icon="工具",
        cn_name="界面工坊",
        group="插件诊断",
        description=description,
        metadata={"legacy_services": ()},
    )
