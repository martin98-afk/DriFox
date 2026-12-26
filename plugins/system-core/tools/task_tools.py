# -*- coding: utf-8 -*-
"""
系统工具插件 — 任务与待办（自包含实现）

todowrite / todoread：待办状态**会话级**（通用 services["window_state"]，
键按 session_id 隔离：todo:<session_id>）；有窗口时状态在 ToolExecutor 的
窗口容器里，插件热重载不丢；无窗口上下文（测试等）回退本模块模块级兜底。
ToolResult 携带 todos 字段回传 UI（UI 从工具结果/窗口容器投影）。
"""
import json
from typing import Dict, List

from app.plugins.sdk import ToolResult
from app.plugins.sdk import ToolResult

# 无窗口上下文（测试等）回退的模块级待办
_module_todo_list: List[Dict] = []


def _module_get_todos() -> List[Dict]:
    return list(_module_todo_list)


def _module_set_todos(todos: List[Dict]) -> List[Dict]:
    global _module_todo_list
    _module_todo_list = list(todos)
    return list(_module_todo_list)


def todo_state_key(session_id) -> str:
    """待办在窗口级 KV 容器中的键：按会话隔离（与 ui/todo_bridge.py 的 todo_key 一致）"""
    sid = str(session_id or "").strip()
    return f"todo:{sid}" if sid else "todo"

GROUP_TODO = "任务与待办"


def _todo_state(tool_ctx):
    """会话级待办状态接口：通用 services["window_state"]（键按 session_id 隔离）。

    任何工具需要窗口级状态时都走同一容器（键值存取），无需为主程序加特制
    代码；待办额外带 session_id 分段，避免同窗口多个会话互相串/互相清。
    无注入（直接调 impl 的测试/无窗口场景）回退模块级兑底。
    """
    ws = ((tool_ctx or {}).get("services") or {}).get("window_state")
    if ws and callable(ws.get("get")) and callable(ws.get("set")):
        key = todo_state_key((tool_ctx or {}).get("session_id"))
        return {
            "get": lambda: ws["get"](key, []) or [],
            "set": lambda todos: ws["set"](key, todos),
        }
    return {"get": _module_get_todos, "set": _module_set_todos}


def _normalize_todos(todos) -> List[Dict]:
    """归一化待办（对齐 UI 期望的键/值）"""
    normalized: List[Dict] = []
    for item in todos or []:
        if not isinstance(item, dict):
            continue
        lower_item = {str(k).lower(): v for k, v in item.items()}
        status = str(lower_item.get("status", "")).lower()
        priority = str(lower_item.get("priority", "medium")).lower()
        content = lower_item.get("content") or lower_item.get("description") or ""
        if not isinstance(content, str):
            # LLM 传参类型不可控：对象/数组转 JSON 文本，其余 str()（UI QLabel/f-string 均要求 str）
            content = json.dumps(content, ensure_ascii=False) if isinstance(content, (dict, list)) else str(content)
        normalized.append(
            {
                "id": lower_item.get("id"),
                "content": content,
                "status": status or "pending",
                "priority": priority or "medium",
            }
        )
    return normalized


_TODOWRITE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "todowrite",
        "description": (
            "创建/更新待办列表。多步骤任务开始即建列表；完成一项立即标 completed，勿批量补标；"
            "开始下一项前置 in_progress(同时只一项)；范围变化同步增删。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "todos": {
                    "type": "array",
                    "description": "完整待办列表，传 [] 清空当前窗口的待办",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string", "description": "序号"},
                            "content": {"type": "string", "description": "内容"},
                            "status": {"type": "string", "description": "pending/in_progress/completed。完成即标 completed，开始下一项前置 in_progress"},
                            "priority": {"type": "string", "description": "优先级: high/medium/low"},
                        },
                        "required": ["content"],
                    },
                },
            },
            "required": ["todos"],
        },
    },
}


def _todowrite_impl(tool_ctx, **kwargs):
    normalized = _normalize_todos(kwargs.get("todos", []))
    _todo_state(tool_ctx)["set"](normalized)
    return ToolResult(
        True,
        content=(
            f"Todo list updated: {len(normalized)} items. "
            "每完成一项立即调用本工具将其标记为 completed，并推进下一项为 in_progress。"
        ),
        todos=normalized,
    )


_TODOREAD_SCHEMA = {
    "type": "function",
    "function": {
        "name": "todoread",
        "description": "读取待办事项列表",
        "parameters": {"type": "object", "properties": {}},
    },
}


def _todoread_impl(tool_ctx, **kwargs):
    todo_list = _todo_state(tool_ctx)["get"]()
    if not todo_list:
        return ToolResult(True, content="No todos", todos=[])
    lines = []
    for i, todo in enumerate(todo_list, 1):
        status = todo.get("status", "")
        if status == "completed":
            status_icon = "✓"
        elif status == "in_progress":
            status_icon = "▶"
        else:
            status_icon = "○"
        content = todo.get("content", "")
        priority = todo.get("priority", "medium")
        lines.append(f"{i}. [{priority}] {status_icon} {content}")
    return ToolResult(True, content="\n".join(lines), todos=list(todo_list))


def _preview_todoread(tool_args: dict) -> str:
    label = "查看待办事项"
    offset = tool_args.get("offset")
    limit = tool_args.get("limit")
    if offset is not None and limit is not None and offset > 1:
        label += f" (第 {offset}-{offset + limit - 1} 行)"
    elif offset is not None and offset > 1:
        label += f" (从第 {offset} 行)"
    elif limit is not None:
        label += f" (前 {limit} 行)"
    return label


def _preview_todowrite(tool_args: dict) -> str:
    todos = tool_args.get("todos", [])
    count = len(todos) if isinstance(todos, list) else 0
    return "更新待办事项" + (f" ({count}项)" if count else "")


def _summarize_todo(tool_name, tool_args, tool_content):
    """待办工具压缩摘要（从 history_compactor 迁出）"""
    if tool_name == "todowrite":
        return "[todo] updated task list"
    content_len = len(tool_content or "")
    return f"[todoread] read todo list ({content_len:,} chars)"


def register(registry):
    registry.register(
        "todowrite", _TODOWRITE_SCHEMA, impl=_todowrite_impl,
        danger="dangerous", icon="todo", cn_name="更新待办",
        group=GROUP_TODO, description="创建/更新待办",
        aliases=["TodoWrite", "todo_write"],
        preview=_preview_todowrite,
        summarize=_summarize_todo,
        metadata={"legacy_services": ("window_state",), "discovery_intent": "todo_write", "protect": True, "ui_managed": True, "no_offload": True},  # 待办内容压缩时完整保留；UI 专属处理；结果小不落盘
    )
    registry.register(
        "todoread", _TODOREAD_SCHEMA, impl=_todoread_impl,
        danger="safe", icon="todo", cn_name="查看待办",
        group=GROUP_TODO, description="读取待办列表",
        aliases=["TodoRead", "todo_read"],
        render_mode="inline",
        preview=_preview_todoread,
        metadata={"legacy_services": ("window_state",), "discovery_intent": "todo_read", "ui_managed": True, "no_prune": True, "no_offload": True},  # UI 专属；结果小且语义完整，截断/落盘都会破坏关键信息
        summarize=_summarize_todo,
    )
