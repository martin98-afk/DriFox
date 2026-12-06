# -*- coding: utf-8 -*-
"""子代理派发、线程控制与结果回传。"""

import uuid

import orjson
from loguru import logger

from app.plugins.contracts.subagent import model_tier_parameter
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


def dispatch_task(
    tool_ctx, agent: str = "build", task: str = "", *, context: str = "", share_context: bool = False,
    model: str = "", model_tier: str = "", model_profile: str = "",
) -> ToolResult:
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
        model_tier=model_tier,
        model_profile=model_profile,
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
            "可用 subagent_status 查进度，subagent_thread 的 send 追加或纠偏、close 关闭。\n"
            "用 subagent_list(query=名称或职责) 搜索完整预设目录。多个独立任务要并行时，分多次调用本工具。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "完整任务说明，子代理只看得到这里写的内容。"},
                "agent": {
                    "type": "string",
                    "description": "目标预设 ID。传 \"?\" 浏览预设首页。留空用 build。",
                },
                "context": {"type": "string", "description": "补充上下文（可选）：路径、结论、约束等。"},
                "model_tier": model_tier_parameter(),
                "model_profile": {
                    "type": "string",
                    "description": (
                        "模型档案 ID，取值见 subagent_list 返回的 model_profiles；"
                        "分级未开启时该参数无效。优先于 model_tier 与预设档案。"
                    ),
                },
                "model": {"type": "string", "description": "分级模式下可指定 供应商:模型，外部代理可指定插件模型 ID。"},
                "share_context": {
                    "type": "boolean",
                    "description": "是否把主对话历史摘要共享给子代理（默认 false）。",
                    "default": False,
                },
            },

        },
    },
}


_PAGE_LIMIT = 6
_LIST_SCHEMA = {
    "type": "function",
    "function": {
        "name": "subagent_list",
        "description": "从完整预设目录搜索 ID、显示名和职责，返回可派发的 ID。已知名称时直接传 query。"
                       "浏览时沿 next_offset 翻页，total 表示全库匹配数。"
                       "同时返回 model_profiles：可用的模型分级档案（id/名称/适用场景），"
                       "派发任务的 model_profile 只从这里取值；分级未开启时为空。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "名称、ID 或职责关键词；省略可浏览目录。"},
                "offset": {"type": "integer", "minimum": 0, "description": "上一页的 next_offset，沿用同一 query。"},
                "limit": {"type": "integer", "minimum": 1, "maximum": _PAGE_LIMIT},
            },
        },
    },
}


def _list_impl(tool_ctx, query="", offset=0, limit=_PAGE_LIMIT):
    manager = tool_ctx.get("sub_agent_manager")
    if manager is None:
        return ToolResult(False, error="子代理服务未就绪")
    if not isinstance(query, str) or type(offset) is not int or offset < 0:
        return ToolResult(False, error="query 须为文本，offset 须为非负整数")
    if type(limit) is not int or not 1 <= limit <= _PAGE_LIMIT:
        return ToolResult(False, error=f"limit 须为 1 到 {_PAGE_LIMIT} 的整数")

    term = query.strip().casefold()
    matches = []
    for row in manager.list_profiles():
        identity = row["id"].casefold()
        label = row["display_name"].casefold()
        if term in (identity, label):
            rank = 0
        elif term in identity or term in label:
            rank = 1
        elif term in (row["description"] or "").casefold():
            rank = 2
        else:
            continue
        matches.append((rank, identity, row["id"], row))
    matches.sort(key=lambda entry: entry[:3])

    items = []
    for _, _, _, row in matches[offset : offset + limit]:
        item = {key: value for key, value in row.items() if value}
        if item.get("display_name") == item["id"]:
            item.pop("display_name")
        description = row["description"] or ""
        item["description"] = description if len(description) <= 100 else description[:99] + "…"
        items.append(item)
    end = offset + len(items)
    content = {
        "total": len(matches),
        "next_offset": end if end < len(matches) else None,
        "items": items,
    }
    # 档案清单与预设目录同源返回：模型不必再去翻插件配置文件才知道有哪些档位
    catalog = getattr(manager, "list_model_profiles", None)
    if callable(catalog):
        try:
            content["model_profiles"] = catalog()
        except Exception as exc:  # noqa: BLE001 - 档案不可用不影响预设查询
            logger.warning(f"[system-subagent] 模型档案清单读取失败: {exc}")
    return ToolResult(True, content=content)


def register(registry):
    registry.register(
        "subagent", _LAUNCH_SCHEMA, impl=dispatch_task, danger="dangerous", icon="设置-subagent",
        cn_name="派发任务", group=GROUP_SUBAGENT, description="启动后台子代理", keep_in_content=True,
        preview=lambda args: str(args.get("task") or "")[:120],
        metadata={"subagent_task": True, "permission_task": True, "permission_task_agent": True,
                  "subagent_result_injector": _inject_subagent_result},
    )
    registry.register(
        "subagent_list", _LIST_SCHEMA, impl=_list_impl, danger="safe", icon="设置-subagent",
        cn_name="查询子代理预设", description="查询子代理预设", group=GROUP_SUBAGENT,
    )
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
                            "enum": ["status", "history", "wait", "send", "pause", "resume", "stop", "retry", "fork", "close"],
                        },
                        "thread_id": {"type": "string", "description": "除多线程 wait 外必填"},
                        "thread_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "wait 同时等待这些线程，返回最先到达的父会话事件；after 为上次 cursor",
                        },
                        "question_id": {"type": "string", "description": "send 回答指定问题时传入该问题的 event_id"},
                        "turn_id": {"type": "string", "description": "普通 send 跟随线程最新轮次。答复指定问题或从历史轮次 fork 时可指定原 turn_id。"},
                        "message": {"type": "string", "description": "send 用于追问或运行中插话，fork 填分支任务，close 可填关闭原因"},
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
