# -*- coding: utf-8 -*-
"""system-timer 定时任务工具：create / list / cancel。

调度器由桌面 UI 组件在主线程维护。后端工具通过宿主能力读写任务；
同进程运行时兼容原来的本地调度器。工具本身不操作 Qt 对象。
"""

import math
from functools import partial
from types import SimpleNamespace
from datetime import datetime, timedelta
from typing import Any, Optional

from drifox_zero.sdk import ToolResult

# ui 组件在宿主里的注册模块名（ui_plugin_registry.load_plugin 命名规则）
_UI_MODULE = "ui_plugin_system_timer"
_SCHEDULER_CAP = "service.qt_frontend:timer_scheduler"

# 可订阅事件：与 ui/scheduler.py 的 EVENT_NAMES 保持一致（backend 真实转发集）
_EVENT_NAMES = (
    "stream_finished",
    "stream_started",
    "messages_updated",
    "error_occurred",
    "session_changed",
)

_TIMER_SCHEMA = {
    "type": "function",
    "function": {
        "name": "timer",
        "description": (
            "定时或事件触发当前会话新一轮对话。仅存内存，切换会话后仍有效，重启或移除会话后失效。定时三选一：delay_seconds/fire_at/interval_minutes；事件用 trigger=event + event，可定 watch。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["create", "list", "cancel"],
                    "description": "创建、列出或取消",
                },
                "prompt": {"type": "string", "description": "创建必填，触发时发送"},
                "delay_seconds": {
                    "type": "integer",
                    "description": "延迟秒数",
                },
                "fire_at": {
                    "type": "string",
                    "description": ("YYYY-MM-DD HH:MM[:SS]（过去则拒绝）或 HH:MM[:SS]（过去则明天）"),
                },
                "interval_minutes": {"type": "integer", "description": "循环间隔（分钟）"},
                "mode": {
                    "type": "string",
                    "enum": ["queue", "skip", "hook"],
                    "description": ("queue 排队（默认）/skip 跳过/hook 静默注入"),
                },
                "task_id": {"type": "string", "description": "取消目标 ID"},
                "all": {"type": "boolean", "description": "取消当前会话全部任务"},
                "trigger": {
                    "type": "string",
                    "enum": ["time", "event"],
                    "description": "time（默认）或 event",
                },
                "event": {
                    "type": "string",
                    "enum": [
                        "stream_finished",
                        "stream_started",
                        "messages_updated",
                        "error_occurred",
                        "session_changed",
                    ],
                    "description": ("事件触发必填"),
                },
                "watch": {
                    "type": "string",
                    "description": ("默认当前会话；session:<id>/window:<id>/agent:<角色名>[@会话短ID]/*"),
                },
                "repeat": {
                    "type": "boolean",
                    "description": "事件重复触发，默认仅一次",
                },
                "cooldown_seconds": {
                    "type": "integer",
                    "description": "重复事件最短间隔，默认 5 秒",
                },
                "max_fires": {
                    "type": "integer",
                    "description": "重复事件次数上限，默认 100，最多 1000",
                },
            },
            "required": ["action"],
        },
    },
}


def register(registry):
    registry.register(
        "timer",
        _TIMER_SCHEMA,
        impl=_timer_impl,
        danger="safe",
        icon="clock",
        cn_name="定时任务",
        group="自动化",
        description="定时任务管理：创建一次性/循环定时任务，到期后自动向当前会话发送触发消息",
        aliases=["Timer", "ScheduleTask", "schedule", "timer_task"],
    )


def _resolve_scheduler():
    """从 ui 组件模块取调度器单例（ui 未加载返回 None，由调用方报错）。"""
    import sys

    getter = getattr(sys.modules.get(_UI_MODULE), "get_scheduler", None)
    return getter() if callable(getter) else None


def _session_id_of(tool_ctx: Optional[dict]) -> str:
    return str((tool_ctx or {}).get("session_id") or "").strip()


def _as_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return {"true": True, "false": False}.get(value.strip().lower())
    return None


def _as_positive_int(value: Any, *, scale: int = 1) -> Optional[int]:
    """归一为正整数；无法解析或非正数返回 None（视同未提供）。"""
    try:
        if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
            return None
        num = int(value)
        if not math.isfinite(float(num) * scale):
            return None
    except TypeError, ValueError, OverflowError:
        return None
    return num if num > 0 else None


def _parse_fire_at(value: Any) -> tuple[Optional[int], Optional[datetime], str]:
    """解析 fire_at 为「距现在的延迟秒数」与目标时刻。

    双格式（本地时间）：完整时间戳 YYYY-MM-DD HH:MM[:SS]（空格或 T 分隔），
    已过去即报错；纯 HH:MM[:SS] 取今天该时刻，已过自动顺延明天。
    返回 (delay_seconds, target, error)，未提供时三值均空，成功时 error 为空。
    """
    text = str(value or "").strip()
    if not text:
        return None, None, ""
    now = datetime.now()
    target: Optional[datetime] = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            target = datetime.strptime(text, fmt)
            break
        except ValueError:
            continue
    time_only = target is None
    if time_only:
        for fmt in ("%H:%M:%S", "%H:%M"):
            try:
                hhmm = datetime.strptime(text, fmt)
            except ValueError:
                continue
            target = now.replace(hour=hhmm.hour, minute=hhmm.minute, second=hhmm.second, microsecond=0)
            break
    if target is None:
        return None, None, f"无法解析 fire_at：{text}，支持 'YYYY-MM-DD HH:MM[:SS]' 或 'HH:MM[:SS]'"
    # 本地钟表可能跳过一小时，或在回拨时同一时刻出现两次。只向单调时钟提交实际秒差。
    now_stamp = now.timestamp()
    for day in range(2 if time_only else 1):
        wall = target + timedelta(days=day)
        valid = False
        for fold in (0, 1):
            candidate = wall.replace(fold=fold)
            try:
                stamp = candidate.timestamp()
                if datetime.fromtimestamp(stamp) != wall:
                    continue
            except (OSError, OverflowError, ValueError):
                continue
            valid = True
            if stamp > now_stamp:
                return math.ceil(stamp - now_stamp), candidate, ""
        if not valid and not (time_only and wall <= now):
            return None, None, f"fire_at 指定的本地时刻 {wall:%Y-%m-%d %H:%M:%S} 不存在或超出系统范围"
    return None, None, f"fire_at 指定的时刻 {target:%Y-%m-%d %H:%M:%S} 已过去"


def _timer_impl(tool_ctx, **kwargs) -> ToolResult:
    action = str(kwargs.get("action") or "").strip().lower()
    if action not in ("create", "list", "cancel"):
        return ToolResult(False, error=f"未知 action：{action or '(空)'}，可用值 create/list/cancel")

    session_id = _session_id_of(tool_ctx)
    if not session_id:
        return ToolResult(False, error="拿不到当前会话 session_id，无法管理定时任务")
    try:
        pool = tool_ctx.get("capabilities") or {}
        remote = pool.get(_SCHEDULER_CAP)
        if callable(remote):
            scheduler = SimpleNamespace(
                add_task=partial(remote, "add_task"),
                add_event_task=partial(remote, "add_event_task"),
                resolve_watch=lambda watch, sid: remote("resolve_watch", watch=watch, session_id=sid),
                list_tasks=partial(remote, "list_tasks", session_id=session_id),
                cancel=partial(remote, "cancel"),
            )
        else:
            scheduler = _resolve_scheduler()
        if scheduler is None:
            return ToolResult(False, error="定时调度器不可用（当前宿主未运行系统定时任务）")
        if action == "create":
            return _create(scheduler, tool_ctx, kwargs)
        if action == "list":
            return _list(scheduler, tool_ctx)
        return _cancel(scheduler, tool_ctx, kwargs)
    except (RuntimeError, ValueError, OSError) as exc:
        return ToolResult(False, error=f"定时调度器调用失败：{exc}")


def _create(scheduler, tool_ctx, kwargs: dict) -> ToolResult:
    prompt = str(kwargs.get("prompt") or "").strip()
    if not prompt:
        return ToolResult(False, error="创建定时任务必须提供 prompt（到期后发送的触发消息）")
    session_id = _session_id_of(tool_ctx)

    mode_val = str(kwargs.get("mode") or "queue").strip().lower()
    if mode_val not in ("queue", "skip", "hook"):
        return ToolResult(False, error=f"非法 mode：{mode_val}，可用值 queue/skip/hook")
    trigger = str(kwargs.get("trigger") or "time").strip().lower()
    if trigger not in ("time", "event"):
        return ToolResult(False, error=f"非法 trigger：{trigger}，可用值 time/event")
    window_id = str((tool_ctx or {}).get("window_id") or "")
    if trigger == "event":
        return _create_event(scheduler, session_id, prompt, kwargs, mode_val, window_id)

    delay_val = _as_positive_int(kwargs.get("delay_seconds"))
    interval_val = _as_positive_int(kwargs.get("interval_minutes"), scale=60)
    for key, value in (("delay_seconds", delay_val), ("interval_minutes", interval_val)):
        if kwargs.get(key) is not None and value is None:
            return ToolResult(False, error=f"{key} 必须是正整数")
    fire_delay, fire_target, fire_err = _parse_fire_at(kwargs.get("fire_at"))
    if fire_err:
        return ToolResult(False, error=fire_err)
    provided = [
        name
        for name, val in (("delay_seconds", delay_val), ("interval_minutes", interval_val), ("fire_at", fire_delay))
        if val is not None
    ]
    if len(provided) > 1:
        return ToolResult(False, error="delay_seconds / interval_minutes / fire_at 只能三选一")
    if not provided:
        return ToolResult(
            False,
            error="必须提供触发时机：一次性任务用 delay_seconds 或 fire_at，循环任务用 interval_minutes",
        )

    task = scheduler.add_task(
        session_id=session_id,
        prompt=prompt,
        delay_seconds=delay_val if delay_val is not None else fire_delay,
        interval_minutes=interval_val,
        mode=mode_val,
        window_id=window_id,
    )
    kind = "循环" if task["type"] == "loop" else "一次性"
    mode_note = {
        "skip": "，会话正忙时将忽略本次触发",
        "hook": "，会话正忙时静默注入当前对话上下文",
    }.get(mode_val, "")
    if task["type"] == "loop":
        when = f"{task['next_fire_seconds'] / 60:.1f} 分钟后首次触发"
    elif fire_target is not None:
        when = f"将于 {fire_target:%Y-%m-%d %H:%M:%S} 触发"
    else:
        when = f"{task['next_fire_seconds']:.0f} 秒后触发"
    return ToolResult(
        True,
        content=(
            f"定时任务已创建（ID: {task['id']}）：{kind}任务，{when}{mode_note}。"
            f"到期后将向本会话自动发送：{prompt[:80]}"
        ),
        data={"task": task},
    )


def _create_event(
    scheduler, session_id: str, prompt: str, kwargs: dict, mode_val: str, window_id: str = ""
) -> ToolResult:
    """事件任务分支：校验事件名与 watch，交给调度器登记。"""
    event = str(kwargs.get("event") or "").strip()
    if event not in _EVENT_NAMES:
        return ToolResult(
            False,
            error=f"trigger=event 需要 event 参数，可用值：{'/'.join(_EVENT_NAMES)}",
        )
    for name in ("delay_seconds", "interval_minutes", "fire_at"):
        if kwargs.get(name) not in (None, ""):
            return ToolResult(False, error=f"事件任务不能用 {name}，请去掉时间触发参数")

    if not callable(getattr(scheduler, "resolve_watch", None)):
        return ToolResult(False, error="调度器不支持事件任务（组件版本不匹配，请重载插件）")
    watch_kind, watch_value, watch_label, watch_err = scheduler.resolve_watch(kwargs.get("watch"), session_id)
    if watch_err:
        return ToolResult(False, error=watch_err)

    repeat = _as_bool(kwargs.get("repeat", False))
    if repeat is None:
        return ToolResult(False, error="repeat 必须是 true 或 false")
    cooldown = _as_positive_int(kwargs.get("cooldown_seconds", 5))
    if cooldown is None:
        return ToolResult(False, error="cooldown_seconds 必须是正整数")
    max_fires = _as_positive_int(kwargs.get("max_fires", 100))
    if max_fires is None:
        return ToolResult(False, error="max_fires 必须是正整数")
    max_fires = min(max_fires, 1000)
    task = scheduler.add_event_task(
        session_id=session_id,
        prompt=prompt,
        event=event,
        watch_kind=watch_kind,
        watch_value=watch_value,
        watch_label=watch_label,
        mode=mode_val,
        repeat=repeat,
        cooldown_seconds=cooldown,
        max_fires=max_fires,
        window_id=window_id,
    )
    life = f"每次命中触发，间隔≥{cooldown}秒，最多{max_fires}次" if repeat else "命中一次后自动结束"
    return ToolResult(
        True,
        content=(
            f"事件任务已创建（ID: {task['id']}）：监听 {watch_label} 的 {event}，{life}。"
            f"命中后将向本会话发送：{prompt[:80]}"
        ),
        data={"task": task},
    )


def _list(scheduler, tool_ctx) -> ToolResult:
    session_id = _session_id_of(tool_ctx)
    tasks = [t for t in scheduler.list_tasks() if t["session_id"] == session_id]
    if not tasks:
        return ToolResult(True, content="当前会话没有定时任务")
    lines = [f"共 {len(tasks)} 个定时任务："]
    for t in tasks:
        if t.get("trigger") == "event":
            life = f"已触发 {t.get('fires', 0)} 次" if t.get("repeat") else "命中一次后结束"
            lines.append(
                f"- [{t['id']}] 事件 {t.get('event')}（监听 {t.get('watch') or '当前会话'}），{life}：{t['prompt'][:60]}"
            )
            continue
        kind = "循环" if t["type"] == "loop" else "一次性"
        minutes, seconds = divmod(math.ceil(t["next_fire_seconds"]), 60)
        remaining = (f"{minutes} 分钟" if minutes else "") + (f"{seconds} 秒" if seconds else "")
        when = f"还有 {remaining}" if remaining else "即将触发"
        lines.append(f"- [{t['id']}] {kind}，{when}：{t['prompt'][:60]}")
    return ToolResult(True, content="\n".join(lines), data={"tasks": tasks})


def _cancel(scheduler, tool_ctx, kwargs: dict) -> ToolResult:
    session_id = _session_id_of(tool_ctx)
    task_id = str(kwargs.get("task_id") or "").strip()
    cancel_all = _as_bool(kwargs.get("all", False))
    if cancel_all is None:
        return ToolResult(False, error="all 必须是 true 或 false")
    if task_id and cancel_all:
        return ToolResult(False, error="task_id 和 all=true 只能指定一个")
    if not task_id and not cancel_all:
        return ToolResult(False, error="取消任务需要提供 task_id，或 all=true 取消当前会话全部任务")
    removed = scheduler.cancel(task_id=task_id, all_tasks=cancel_all, session_id=session_id)
    if cancel_all:
        return ToolResult(True, content=f"已取消当前会话的 {removed} 个定时任务")
    if removed:
        return ToolResult(True, content=f"定时任务 {task_id} 已取消")
    return ToolResult(False, error=f"未找到任务 {task_id}（可能已触发、已取消或不属于当前会话）")
