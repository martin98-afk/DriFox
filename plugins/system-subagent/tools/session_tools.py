"""独立会话工具，和子代理共用工具分组。"""

from app.plugins.sdk import ToolResult


def _register(registry, name, action, label, description, properties, required):
    def run(tool_ctx, **arguments):
        capabilities = tool_ctx.get("capabilities")
        if capabilities is None or "session.thread" not in capabilities:
            return ToolResult(False, error="当前环境不支持独立会话")
        try:
            return ToolResult(True, content=capabilities["session.thread"](action, **arguments))
        except (RuntimeError, ValueError, TypeError) as exc:
            return ToolResult(False, error=str(exc))

    registry.register(
        name,
        {
            "type": "function",
            "function": {
                "name": name,
                "description": description,
                "parameters": {
                    "type": "object",
                    "properties": properties,
                    "required": required,
                },
            },
        },
        impl=run,
        danger="dangerous" if action == "create" else "safe",
        icon="设置-subagent",
        cn_name=label,
        group="子代理",
        description=description,
        metadata={"legacy_services": []},
    )


def register(registry):
    _register(
        registry,
        "create_thread",
        "create",
        "创建独立会话",
        "在用户明确要求另开会话时创建普通会话并提交首条任务，在工作区侧栏可找到。"
        "首条任务须包含所需背景。当前会话内的子任务用 subagent。",
        {
            "prompt": {"type": "string", "description": "首条任务及必要上下文"},
            "title": {"type": "string", "description": "工作区侧栏显示的会话标题"},
            "environment": {
                "type": "string",
                "enum": ["local", "worktree"],
                "description": "默认 local 使用当前目录，worktree 从当前 Git HEAD 新建工作树",
            },
        },
        ["prompt"],
    )
    _register(
        registry,
        "wait_threads",
        "wait",
        "等待独立会话",
        "等待本会话创建的独立会话空闲、报错或需要用户处理，任一目标就绪即返回。",
        {
            "thread_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 16},
            "timeout": {"type": "integer", "minimum": 0, "maximum": 10, "description": "秒，默认 10"},
        },
        ["thread_ids"],
    )
    _register(
        registry,
        "read_thread",
        "read",
        "读取独立会话",
        "分页读取本会话创建的独立会话中的任务与回复正文。",
        {
            "thread_id": {"type": "string", "description": "create_thread 返回的 thread_id"},
            "offset": {"type": "integer", "minimum": 0},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        },
        ["thread_id"],
    )
