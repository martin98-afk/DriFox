# -*- coding: utf-8 -*-
"""运行面板的历史数据提供者（会话重载路径）

会话重载会把消息批次重渲成新卡，此时插件桥接层（``SubAgentRunBridge``）里没有
任何运行态：任务结束即出表，历史卡因此看不到子智能体行。运行面板要回看历史，
只能从落库的 tool 消息侧重建——形如成果栏（``ToolResult.artifacts`` 随消息落库，
``render_batch_to_assistant_card`` 灌回卡片）。

本模块即那个转换层：主程序按 ``CardInlinePanelInfo.history_loader`` 调用
``load_history_items(batch, host) -> items``，主程序不含任何子智能体业务。

数据链：``subagent_para`` 的 tool 结果 JSON 里带 ``task_ids`` → 分发给面板
``restore_items`` → 面板逐行 ``show_completed_task``。任务详情优先取插件表
（跨重启仍在），缺失时回退内存归档（同进程刚跑完、DB 未落的情况）。
"""

import json
import re
from typing import Any, Dict, List, Optional

from drifox_zero.sdk import use
from loguru import logger

extensions_capabilities = use("service.extension_host:capabilities")
tools_registry = use("service.tool_service:catalog")
ui_window_services = use("service.qt_frontend:window_services")

# subagent_para 结果里的任务 id 形态：uuid4（含历史 f"agent_xxxxxxxx" 形式）
_UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE)
_AGENT_ID_RE = re.compile(r"\bagent_[0-9a-f]{8,}\b", re.IGNORECASE)

_SUBAGENT_TOOL_NAMES = frozenset(
    {
        "subagent",
        "subagent_reply",
        "subagent_para",
        "subagent_thread",
        "task",
        "taskbatch",
        "batch",
        "subagents-para",
        "subagent-para",
    }
)


def _is_subagent_tool(msg: Dict[str, Any]) -> bool:
    """该 tool 消息是否由子智能体派发工具产生（含历史别名）。"""
    try:

        from drifox_zero.sdk import ToolNameMapper

        native = ToolNameMapper.to_native(str(msg.get("name") or ""))
        reg = tools_registry().get(native)
        if reg is not None and reg.metadata and reg.metadata.get("subagent_task"):
            return True
    except Exception:  # noqa: BLE001 - 注册表不可用时回退名字白名单
        pass
    return str(msg.get("name") or "").lower() in _SUBAGENT_TOOL_NAMES


def _extract_task_ids(msg: Dict[str, Any]) -> List[str]:
    """从该轮 tool 结果里取 task_ids（JSON/repr 优先，退化到全文 id 扫描）。

    落库形态说明：``ToolResult`` 的消息 content 经 ``str(result)`` 落库，是
    ``{'task_ids': [...]}`` 这种 Python repr（单引号），``json.loads`` 解析不了，
    故要补 ``ast.literal_eval``；两者都失败（结果被截断/包了说明文字）时再全文扫 id。
    """
    content = msg.get("content")
    if isinstance(content, (dict, list)):
        data: Any = content
    else:
        text = str(content or "")
        if not text:
            return []
        data = None
        try:
            data = json.loads(text)
        except ValueError, TypeError:
            try:
                import ast

                data = ast.literal_eval(text)
            except ValueError, TypeError, SyntaxError, MemoryError, RecursionError:
                data = None
        if data is None:
            if msg.get("name") == "subagent_thread":
                return []
            found = _UUID_RE.findall(text) + _AGENT_ID_RE.findall(text)
            return list(dict.fromkeys(found))

    ids: List[str] = []
    if isinstance(data, dict):
        raw = data.get("task_ids")
        if isinstance(raw, list):
            ids.extend(str(x) for x in raw if x)
        elif isinstance(raw, str) and raw.strip():
            ids.append(raw.strip())
    elif isinstance(data, list) and msg.get("name") != "subagent_thread":
        ids.extend(str(x) for x in data if isinstance(x, str) and x)
    return list(dict.fromkeys(ids))


def _manager_for(host: Any) -> Optional[Any]:
    """取该窗口管理器（插件宿主未就绪返回 None）。

    host 优先（卡片所属窗口，多窗口隔离）；缺省退回活跃窗口——历史批次渲染时
    卡片可能还没挂进主窗口的父链，沿父链找不到宿主。
    """
    window_id = str(getattr(host, "_window_id", "") or "") if host is not None else ""
    if not window_id:
        try:


            mw = extensions_capabilities.active_main_widget()
            window_id = str(getattr(mw, "_window_id", "") or "") if mw is not None else ""
        except Exception:  # noqa: BLE001 - 窗口解析不可用按无宿主
            window_id = ""
    if not window_id:
        return None
    try:


        facade = ui_window_services.get_window_services().get("subagent", window_id)
    except Exception as e:  # noqa: BLE001 - 服务表不可用按无数据
        logger.debug(f"[system-subagent] 历史回填取服务失败: {e}")
        return None
    return getattr(facade, "manager", None) if facade is not None else None


def _task_item(manager: Any, task_id: str) -> Optional[Dict[str, Any]]:
    """单个任务 → 面板行数据；查不到返回 None。"""
    data: Dict[str, Any] = {}
    try:
        data = manager.get_task_logs(task_id) or {}
    except Exception as e:  # noqa: BLE001 - 查询失败按无数据处理
        logger.debug(f"[system-subagent] 历史回填查询失败 {task_id}: {e}")
    if not data.get("found"):
        return None
    summary = dict(data.get("summary") or {})
    status = str(data.get("status") or summary.get("status") or "")
    error = str(summary.get("error") or data.get("error") or "")
    # 运行中/未知状态不补行：运行态由桥接层投影，历史路径只管已完成
    if status in ("running", "unknown", ""):
        return None
    return {
        "task_id": task_id,
        "agent_name": str(summary.get("display_name") or summary.get("agent_name") or data.get("agent_name") or ""),
        "description": str(summary.get("task_description") or data.get("task_description") or ""),
        "model_name": str(summary.get("model_name") or ""),
        "tool_call_count": int(summary.get("tool_call_count") or 0),
        "elapsed_seconds": int(summary.get("elapsed_seconds") or 0),
        "context_usage": str(summary.get("context_usage") or ""),
        "success": not error,
    }


def _thread_id_for(manager: Any, task_id: str) -> str:
    """task_id → 所属子线程 thread_id（追问/重试/恢复沿用同一 thread）。

    运行管理器内存映射优先，其次 thread_store 持久表；取不到回退 task_id
    （旧数据 / 无线程存储的窗口）。
    """
    mapping = getattr(manager, "_task_thread_ids", None)
    if mapping is not None:
        try:
            tid = str(mapping.get(task_id) or "")
        except Exception:  # noqa: BLE001 - 映射读取失败按独立线程
            tid = ""
        if tid:
            return tid
    store = getattr(manager, "thread_store", None)
    if store is not None:
        try:
            tid = str(store.thread_for_turn(task_id) or "")
        except Exception:  # noqa: BLE001 - 存储查询失败按独立线程
            tid = ""
        if tid:
            return tid
    return task_id


def load_history_items(batch: Any, host: Any, *, background=None):
    """卡片的 ``history_loader``：把该批次里派发的子智能体任务整理成面板行数据。

    Args:
        batch: 该 assistant 卡对应的消息批次（含 tool 消息）
        host: 宿主窗口（可取 window_id 反查窗口服务）

    Returns:
        ``restore_items`` 入参；空列表 = 本卡无历史任务（宿主不会创建空面板）。
    """
    if not batch or not isinstance(batch, (list, tuple)):
        return []
    tools = [m for m in batch if isinstance(m, dict) and m.get("role") == "tool"]
    if not tools:
        return []
    manager = _manager_for(host)
    if manager is None:
        return []
    if background is None:
        return _history_rows(tools, manager)

    # 只有窗口服务解析需要 Qt。工具识别、日志与线程归属查询全部在受管后台任务执行。
    def load(complete):
        background(
            lambda task: _history_rows(tools, manager, task),
            name="subagent-history",
            on_done=complete,
            on_error=lambda exc: logger.debug(f"[system-subagent] 历史回填失败 {exc}"),
        )

    return load


def _history_rows(tools, manager, task=None) -> List[Dict[str, Any]]:
    task_ids: List[str] = []
    for msg in tools:
        if task is not None and task.cancelled():
            return []
        if not _is_subagent_tool(msg):
            continue
        task_ids.extend(_extract_task_ids(msg))
    items: List[Dict[str, Any]] = []
    by_key: Dict[str, int] = {}
    for task_id in dict.fromkeys(task_ids):
        if task is not None and task.cancelled():
            return []
        item = _task_item(manager, task_id)
        if item is None:
            continue
        # 同一子线程的追问/重试只占一行（行 key = thread_id），用最新轮次状态覆盖
        row_key = _thread_id_for(manager, task_id)
        item["task_id"] = row_key
        if row_key != task_id:
            item["current_task_id"] = task_id
        if row_key in by_key:
            items[by_key[row_key]] = item
        else:
            by_key[row_key] = len(items)
            items.append(item)
    return items
