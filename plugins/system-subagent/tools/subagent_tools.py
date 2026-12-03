# -*- coding: utf-8 -*-
"""子代理派发、线程控制与结果回传。"""

import uuid

import orjson
from loguru import logger

from app.plugins.sdk import ToolResult
from app.plugins.sdk import make_summarize_from_preview

GROUP_SUBAGENT = "子代理"

# ============================================================
# schema
# ============================================================

_SUBAGENT_STATUS_SCHEMA = {
    "type": "function",
    "function": {
        "name": "subagent_status",
        "description": (
            "查子代理任务状态。task_ids 不传只查一次刚完成的；指定 task_id 始终可查。\n"
            "运行中任务勿重复查，完成后自动发[后台任务状态]通知，届时再查。轮询卡死。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task_ids": {
                    "type": "array",
                    "description": "任务ID列表(不传则查刚完成的，仅一次)",
                    "items": {"type": "string"},
                },
                "with_log": {"type": "boolean", "description": "含执行日志(默认False)"},
                "with_result": {"type": "boolean", "description": "含执行结果(默认True)"},
            },
        },
    },
}

# ============================================================
# impl
# ============================================================


def dispatch_task(tool_ctx, agent: str = "build", task: str = "", *, context: str = "", share_context: bool = False, model: str = "") -> ToolResult:
    manager = tool_ctx.get("sub_agent_manager")
    if not manager:
        return ToolResult(False, error="子代理管理器未初始化")
    agent = str(agent or "build").strip()
    task = str(task or "").strip()
    if agent == "?":
        return _list_impl(tool_ctx)
    if not task:
        return ToolResult(False, error="task 必填")

    body = task if not context else f"{task}\n\n## 补充上下文\n{context}"
    task_id = str(uuid.uuid4())
    ok = manager.execute_task(
        task_id=task_id,
        agent_name=agent,
        task_description=body,
        model=model,
        parent_context="",
        on_finished=None,
        on_error=None,
        share_context=bool(share_context),
        session_id=str(tool_ctx.get("session_id") or ""),
    )
    if not ok:
        info = getattr(manager, "_finished_tasks", {}).get(task_id) or {}
        return ToolResult(False, error=f"派发失败（{agent}）：{info.get('error') or '任务未启动'}")
    return ToolResult(
        True,
        content={
            "task_id": task_id,
            "thread_id": task_id,
            "thread_ids": [task_id],
            "task_ids": [task_id],
            "agent": agent,
            "status": "running",
        },
    )


def _subagent_status_impl(tool_ctx, **kwargs):
    manager = tool_ctx.get("sub_agent_manager")
    if not manager:
        return ToolResult(False, error="子代理管理器未初始化")
    task_ids = kwargs.get("task_ids")
    with_log = kwargs.get("with_log", False)
    with_result = kwargs.get("with_result", True)
    session_id = tool_ctx.get("session_id", "")
    if task_ids:
        if isinstance(task_ids, list):
            id_list = [str(tid).strip() for tid in task_ids if tid]
        else:
            id_list = [tid.strip() for tid in str(task_ids).split(",") if tid.strip()]
        return manager.get_tasks_status_with_details(id_list, with_log, with_result, session_id=session_id)
    return manager.get_all_active_tasks_with_details(with_log, with_result, session_id=session_id)


def _send_parent_impl(tool_ctx, *, kind="report", message=""):
    send = tool_ctx.get("parent_messenger")
    if not callable(send):
        return ToolResult(False, error="此工具仅供由父会话派发的子代理调用")
    try:
        return ToolResult(True, content=send(kind, message))
    except (ValueError, RuntimeError) as exc:
        return ToolResult(False, error=str(exc))


def _subagent_thread_impl(tool_ctx, **kwargs):
    manager = tool_ctx.get("sub_agent_manager")
    if not manager:
        return ToolResult(False, error="子代理管理器未初始化")
    try:
        if kwargs.get("action") == "wait" and "thread_ids" in kwargs:
            return ToolResult(
                True,
                content=manager.wait_threads(
                    tool_ctx.get("session_id"),
                    kwargs["thread_ids"],
                    after=int(kwargs.get("after", 0)),
                    timeout=int(kwargs.get("timeout", 10)),
                ),
            )
        result = manager.control_thread(
            tool_ctx.get("session_id"),
            kwargs["action"],
            kwargs["thread_id"],
            question_id=kwargs.get("question_id", ""),
            turn_id=kwargs.get("turn_id", ""),
            message=kwargs.get("message", ""),
            after=int(kwargs.get("after", 0)),
            limit=int(kwargs.get("limit", 50)),
            timeout=int(kwargs.get("timeout", 0)),
        )
        return ToolResult(True, content=result)
    except (ValueError, TypeError, KeyError, RuntimeError) as exc:
        return ToolResult(False, error=str(exc))


def _preview_subagent_status(tool_args: dict) -> str:
    task_ids = tool_args.get("task_ids", [])
    if isinstance(task_ids, list) and task_ids:
        return f"查询子代理状态 ({', '.join(str(t)[:12] for t in task_ids[:3])})"
    return "查询子代理状态"


def _inject_subagent_result(
    send,
    task_id: str,
    result: str,
    success: bool,
    agent_name: str,
    task_description: str,
    mode: str = "hook",
) -> bool:
    """子代理结果注入（插件所有物）：构建文案并经 session.send 发送。

    由管理器完成链经 ToolRegistry metadata 发现并调用（send 为 session.send
    裸 callable）。流式中经 hook 通道静默注入当前对话上下文（worker 下一轮
    消费，不打断）；空闲时 session.send 自动降级为普通发送开新轮。
    mode 可选 queue/skip/hook。
    """
    if task_id == "__batch_summary__":
        content = str(result or "")
    else:
        status_icon = "✅" if success else "❌"
        agent_label = f"[{agent_name}]" if agent_name else ""
        MAX_RESULT_CHARS = 4096
        if result and len(result) > MAX_RESULT_CHARS:
            result = (
                result[:MAX_RESULT_CHARS] + "\n\n[... 已省略 " + str(len(result) - MAX_RESULT_CHARS) + " 个字符 ...]"
            )
        else:
            result = result or "(无输出)"
        content = (
            f"子代理任务完成: {status_icon} {agent_label} {task_description} (id: {task_id})\n执行结果：\n{result}"
        )
    return bool(send(content, mode=mode, hook_event="SubAgentFinished"))


_LAUNCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "subagent",
        "description": (
            "派发任务给子代理，立即返回 task_id 与 thread_id，任务在后台跑，结果稍后自动回到当前对话。\n"
            "子代理看不到当前对话：task 里必须写全背景、目标、约束、期望产出；大段资料放 context。\n"
            "可随时用 subagent_status 查进度、subagent_reply 追加任务、subagent_message 纠偏、"
            "subagent_close 关闭。\n"
            "用 subagent_list 按需查询可选预设。多个独立任务要并行时，分多次调用本工具。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "完整任务说明，子代理只看得到这里写的内容。"},
                "agent": {
                    "type": "string",
                    "description": "目标预设 ID。传 \"?\" 列出全部可选。留空用 build。",
                },
                "context": {"type": "string", "description": "补充上下文（可选）：路径、结论、约束等。"},
                "model": {"type": "string", "description": "覆盖本次模型（provider/id），留空用子代理自身配置。"},
                "share_context": {
                    "type": "boolean",
                    "description": "是否把主对话历史摘要共享给子代理（默认 false）。",
                    "default": False,
                },
            },

        },
    },
}


_REPLY_SCHEMA = {
    "type": "function",
    "function": {
        "name": "subagent_reply",
        "description": (
            "给一个已存在的子代理追加新任务（续聊）。它会带着之前的上下文继续，"
            "适合「接着刚才的继续」「再补一项」。任务已在跑时请用 subagent_message 纠偏。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string", "description": "子代理实例的 thread_id（派发时返回）。"},
                "task": {"type": "string", "description": "要追加的完整任务说明。"},
            },
            "required": ["thread_id", "task"],
        },
    },
}


_MESSAGE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "subagent_message",
        "description": (
            "给**正在运行**的子代理任务插一句话，它会在下一个安全步读取并调整方向。"
            "不新开任务、不产生额外完成通知。任务已结束请改用 subagent_reply。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string", "description": "子代理实例的 thread_id。"},
                "message": {"type": "string", "description": "要传达的指令，必须针对同一个任务。"},
                "task_id": {
                    "type": "string",
                    "description": "该实例当前正在跑的 task_id；不匹配会被拒绝。",
                },
            },
            "required": ["thread_id", "message"],
        },
    },
}


_CLOSE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "subagent_close",
        "description": "关闭一个不再需要的子代理实例，释放可续聊槽位。内置子代理会立即停止运行。",
        "parameters": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string", "description": "要关闭的实例 thread_id。"},
                "reason": {"type": "string", "description": "关闭原因，会作为该实例的最终摘要保存。"},
            },
            "required": ["thread_id"],
        },
    },
}


_LIST_SCHEMA = {
    "type": "function",
    "function": {"name": "subagent_list", "description": "查询当前可用于派发的预设 ID、职责与执行器。",
                 "parameters": {"type": "object", "properties": {}}},
}


def _list_impl(tool_ctx):
    manager = tool_ctx.get("sub_agent_manager")
    if manager is None:
        return ToolResult(False, error="子代理服务未就绪")
    return ToolResult(True, content=manager.list_profiles())


def _control(tool_ctx, action, thread_id, message="", task_id=""):
    manager = tool_ctx.get("sub_agent_manager")
    if manager is None:
        return ToolResult(False, error="子代理服务未就绪")
    try:
        result = manager.control_thread(tool_ctx.get("session_id"), action, thread_id, message=message, turn_id=task_id)
    except (ValueError, RuntimeError) as exc:
        return ToolResult(False, error=str(exc))
    return ToolResult(True, content=result)


def _reply_impl(tool_ctx, thread_id, task):
    return _control(tool_ctx, "reply", thread_id, task)


def _message_impl(tool_ctx, thread_id, message, task_id=""):
    return _control(tool_ctx, "message", thread_id, message, task_id)


def _close_impl(tool_ctx, thread_id, reason=""):
    return _control(tool_ctx, "close", thread_id, reason)


def register(registry):
    registry.register(
        "subagent", _LAUNCH_SCHEMA, impl=dispatch_task, danger="dangerous", icon="设置-subagent",
        cn_name="派发任务", group=GROUP_SUBAGENT, description="启动后台子代理", keep_in_content=True,
        preview=lambda args: str(args.get("task") or "")[:120],
        metadata={"subagent_task": True, "permission_task": True, "permission_task_agent": True,
                  "subagent_result_injector": _inject_subagent_result},
    )
    for schema, impl, label, danger in (
        (_LIST_SCHEMA, _list_impl, "查询子代理预设", "safe"),
        (_REPLY_SCHEMA, _reply_impl, "续聊子代理", "dangerous"),
        (_MESSAGE_SCHEMA, _message_impl, "子代理插话", "dangerous"),
        (_CLOSE_SCHEMA, _close_impl, "关闭子代理", "dangerous"),
    ):
        name = schema["function"]["name"]
        registry.register(name, schema, impl=impl, danger=danger, icon="设置-subagent",
                          cn_name=label, description=label, group=GROUP_SUBAGENT,
                          keep_in_content=name == "subagent_reply", metadata={"subagent_task": name == "subagent_reply"})

    registry.register(
        "subagent_status",
        _SUBAGENT_STATUS_SCHEMA,
        impl=_subagent_status_impl,
        danger="safe",
        icon="设置-subagent",
        cn_name="查询任务状态",
        group=GROUP_SUBAGENT,
        description="查询子代理状态",
        aliases=["subagent-status", "TaskStatus", "Status"],
        preview=_preview_subagent_status,
        summarize=make_summarize_from_preview(_preview_subagent_status),
    )
    registry.register(
        "send_parent",
        {
            "type": "function",
            "function": {
                "name": "send_parent",
                "description": "向派发任务的主智能体汇报。kind=question 会在本批工具结束后等待对方回答。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "message": {"type": "string"},
                        "kind": {"type": "string", "enum": ["report", "question"]},
                    },
                    "required": ["message"],
                },
            },
        },
        impl=_send_parent_impl,
        danger="safe",
        icon="设置-subagent",
        cn_name="联系主智能体",
        group="协作通信",
        description="汇报进展或向主智能体提问",
    )
    registry.register(
        "subagent_thread",
        {
            "type": "function",
            "function": {
                "name": "subagent_thread",
                "description": "查看、控制、追问或分叉当前会话的子线程。使用 subagent 返回的 thread_id。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["status", "history", "wait", "send", "pause", "resume", "stop", "retry", "fork"],
                        },
                        "thread_id": {"type": "string", "description": "除多线程 wait 外必填"},
                        "thread_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "wait 同时等待这些线程，返回最先到达的父会话事件；after 为上次 cursor",
                        },
                        "question_id": {"type": "string", "description": "send 回答指定问题时传入该问题的 event_id"},
                        "turn_id": {"type": "string", "description": "普通 send 跟随线程最新轮次。答复指定问题或从历史轮次 fork 时可指定原 turn_id。"},
                        "message": {"type": "string", "description": "追问或分叉时的任务"},
                        "after": {"type": "integer", "description": "history 上一页末尾的 seq"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                        "timeout": {"type": "integer", "description": "wait 最多等待的秒数", "maximum": 10},
                    },
                    "required": ["action"],
                },
            },
        },
        impl=_subagent_thread_impl,
        danger="dangerous",
        icon="设置-subagent",
        cn_name="子线程",
        group=GROUP_SUBAGENT,
        description="查看、续聊、分叉和控制子代理线程",
    )
    logger.debug("[system-subagent] 子代理工具已注册")
