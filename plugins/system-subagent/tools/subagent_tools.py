# -*- coding: utf-8 -*-
"""子代理派发、线程控制与结果回传。"""

import uuid

import orjson
from loguru import logger

from drifox_zero.sdk import model_tier_parameter
from drifox_zero.sdk import ToolResult
from drifox_zero.sdk import make_summarize_from_preview

GROUP_SUBAGENT = "子代理"

# ============================================================
# schema
# ============================================================

_SUBAGENT_STATUS_SCHEMA = {
    "type": "function",
    "function": {
        "name": "subagent_status",
        "description": (
            "查子任务状态。完成会自动通知，勿轮询。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task_ids": {
                    "type": "array",
                    "description": "任务ID列表(不传则查刚完成的，仅一次)",
                    "items": {"type": "string"},
                },
                "with_log": {"type": "boolean", "description": "含日志，默认否"},
                "with_result": {"type": "boolean", "description": "含结果，默认是"},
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
    mode: str = "queue",
) -> bool:
    """子代理结果注入（插件所有物）：构建文案并经 session.send 发送。

    由管理器完成链经 ToolRegistry metadata 发现并调用（send 为 session.send
    裸 callable）。流式中经 mailbox hook 通道静默注入当前对话上下文（worker
    下一轮消费，不打断）；空闲时宿主直接落隐藏 delivery，不启动普通父轮次。
    mode 可选 queue/skip/hook。queue 模式在父会话空闲时会启动一轮新对话。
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
    # task_id 作为幂等投递 ID。它只用于内部收件箱/worker 去重，
    # 不再借用用户消息的 _turn_id，内部 delivery 始终保持独立身份。
    send_kwargs = {"mode": mode, "hook_event": "SubAgentFinished"}
    if task_id != "__batch_summary__":
        send_kwargs["event_id"] = task_id
        send_kwargs["subagent_mail"] = {
            "kind": "final",
            "label": str(agent_name or "子代理"),
            "agent": str(agent_name or ""),
            "prompt": str(task_description or ""),
            "body": str(result),
            "thread_id": "",
            "turn_id": str(task_id),
            "event_id": str(task_id),
        }
    return bool(send(content, **send_kwargs))


_LAUNCH_SCHEMA = {
    "type": "function",
    "function": {
        "name": "subagent",
        "description": (
            "后台派发子任务，返回 task_id 和 thread_id，完成自动回报。默认不共享历史。并行任务分别调用；追问或纠偏用 "
            "subagent_thread。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "完整背景、目标、约束与产出"},
                "agent": {
                    "type": "string",
                    "description": "预设 ID，默认 build；? 浏览，按职责查 subagent_list",
                },
                "context": {"type": "string", "description": "补充材料或路径"},
                "model_tier": model_tier_parameter(),
                "model_profile": {
                    "type": "string",
                    "description": (
                        "取 subagent_list 的 model_profiles，优先于档位和预设；未分级无效"
                    ),
                },
                "model": {"type": "string", "description": "模型或供应商:模型；外部代理可用插件模型 ID"},
                "share_context": {
                    "type": "boolean",
                    "description": "共享父对话历史摘要",
                    "default": False,
                },
            },

        },
    },
}


_DEFAULT_LIMIT = 6
_PAGE_LIMIT = 20
_LIST_SCHEMA = {
    "type": "function",
    "function": {
        "name": "subagent_list",
        "description": "按名称、ID 或职责查可派发预设和模型档案。未分级时 model_profiles 为空；翻页沿用 query。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "关键词，省略则浏览"},
                "offset": {"type": "integer", "minimum": 0, "description": "上一页 next_offset"},
                "limit": {"type": "integer", "minimum": 1, "maximum": _PAGE_LIMIT,
                          "description": f"单页条数，默认 {_DEFAULT_LIMIT}，超过上限自动截断"},
            },
        },
    },
}


def _list_impl(tool_ctx, query="", offset=0, limit=_DEFAULT_LIMIT):
    manager = tool_ctx.get("sub_agent_manager")
    if manager is None:
        return ToolResult(False, error="子代理服务未就绪")
    if not isinstance(query, str) or type(offset) is not int or offset < 0:
        return ToolResult(False, error="query 须为文本，offset 须为非负整数")
    if type(limit) is not int or limit < 1:
        return ToolResult(False, error="limit 须为正整数")
    limit = min(limit, _PAGE_LIMIT)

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
        metadata={"discovery_intent": "delegate_code", "subagent_task": True, "permission_task": True, "permission_task_agent": True,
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
        metadata={"discovery_intent": "agent_status"},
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
                "description": "用 subagent 返回的 thread_id 管理本会话子线程。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["status", "history", "wait", "send", "pause", "resume", "stop", "retry", "fork", "close"],
                        },
                        "thread_id": {"type": "string", "description": "多线程 wait 外必填"},
                        "thread_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "wait 等待多个线程，返回首个事件",
                        },
                        "question_id": {"type": "string", "description": "回答问题时传 event_id"},
                        "turn_id": {"type": "string", "description": "回复指定问题或从历史轮次分叉时指定"},
                        "message": {"type": "string", "description": "send 追问或插话；fork 新任务；close 可写原因"},
                        "after": {"type": "integer", "description": "history 上一页末尾的 seq"},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                        "timeout": {"type": "integer", "description": "wait 秒数", "maximum": 10},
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
