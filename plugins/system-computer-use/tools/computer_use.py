# -*- coding: utf-8 -*-
"""用 CUA Driver SDK 提供完整的电脑控制 MCP 工具。"""

from __future__ import annotations
import atexit
import asyncio
import hashlib
import json
import threading
from collections import OrderedDict
from app.tools.result import ToolResult

_ACTIONS = {
    "discover": "",
    "get_state": "get_window_state",
    "get_desktop_state": "get_desktop_state",
    "list_windows": "list_windows",
    "list_apps": "list_apps",
    "click": "click",
    "double_click": "double_click",
    "right_click": "click",
    "type_text": "type_text",
    "press_key": "press_key",
    "hotkey": "hotkey",
    "scroll": "scroll",
    "drag": "drag",
    "set_value": "set_value",
    "verify": "verify_state",
    "run_steps": "run_steps",
    "wait": "wait",
    "launch_app": "launch_app",
    "close_app": "kill_app",
    "bring_to_front": "bring_to_front",
    "set_window_frame": "set_window_frame",
    "clipboard_read": "clipboard_read",
    "clipboard_write": "clipboard_write",
    "call": None,
}
_SCHEMA = {
    "type": "function",
    "function": {
        "name": "computer_use",
        "description": (
            "控制当前电脑。先用 action='discover' 查看 CUA Driver 的完整工具和参数。先读取 get_state "
            "或 get_desktop_state，再根据当前界面操作；优先使用界面元素或语义目标，只有没有可访问元素时才用坐标。"
            "把已确定的连续操作合并到 run_steps，关键操作后重新读取或 verify。输出包含界面文字和可用截图。"
            "视觉坐标使用最新截图的坐标系。action='call' 可调用 discover 列出的其余 CUA Driver 工具，"
            "tool_name 填驱动工具名，arguments 填参数对象。启动或关闭应用、剪贴板及文件等操作仅在用户任务需要时使用。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": list(_ACTIONS),
                    "description": "电脑操作；首次使用先选 discover。",
                },
                "tool_name": {"type": "string", "description": "action='call' 时的 CUA Driver 工具名。"},
                "arguments": {"type": "object", "description": "驱动工具参数，以 discover 返回的 schema 为准。"},
            },
            "required": ["action"],
            "additionalProperties": False,
        },
    },
}
_driver = None
_lock = threading.RLock()
_sessions: OrderedDict[str, None] = OrderedDict()
_MAX_SESSIONS = 128


def _config(ctx):
    read = (ctx.get("capabilities") or {}).get("plugin.config.read")
    try:
        value = read() if callable(read) else {}
    except Exception:  # noqa: BLE001
        value = {}
    return value if isinstance(value, dict) else {}


def _get_driver():
    global _driver
    if _driver is None:
        from cua_driver import CuaDriver

        _driver = CuaDriver.create()
    return _driver


def _run(factory):
    with _lock:
        return asyncio.run(factory(_get_driver()))


def _session_name(tool_ctx):
    raw = str(tool_ctx.get("session_id") or tool_ctx.get("call_id") or "default")
    digest = hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()[:20]
    return f"dfx-{digest}"


def _run_in_session(tool_ctx, tool_name, arguments):
    from cua_driver import StartSessionInput

    session = _session_name(tool_ctx)

    async def invoke(driver):
        if session not in _sessions:
            await driver.start_session(
                StartSessionInput(
                    session=session,
                    capture_scope=None,
                    cursor_theme=None,
                    cursor_motion=None,
                    cursor_badge=None,
                )
            )
        _sessions[session] = None
        _sessions.move_to_end(session)
        while len(_sessions) > _MAX_SESSIONS:
            _sessions.popitem(last=False)
        payload = dict(arguments)
        payload["session"] = session
        return await driver.call_tool(tool_name, json.dumps(payload, ensure_ascii=False))

    with _lock:
        return asyncio.run(invoke(_get_driver()))


def _shutdown():
    global _driver
    with _lock:
        current, _driver = _driver, None
        if current is not None:
            try:
                asyncio.run(current.shutdown())
            except Exception:  # noqa: BLE001
                pass


atexit.register(_shutdown)


def check_runtime():
    """检查 SDK 工具清单，不采集屏幕或执行输入。"""
    try:
        raw = _run(lambda driver: driver.list_tools_json())
        catalog = json.loads(raw)
        tools = catalog.get("tools", []) if isinstance(catalog, dict) else catalog
        if not tools:
            return False, "驱动已启动，但没有可用工具。"
        return True, f"驱动正常，检测到 {len(tools)} 项操作。"
    except Exception as exc:  # noqa: BLE001
        return False, f"驱动检查失败：{str(exc)[:240]}"


def _result(output):
    images = [
        {"mime": item.mime_type, "data": item.data_base64}
        for item in (getattr(output, "images", None) or [])
        if getattr(item, "data_base64", "")
    ]
    text = str(getattr(output, "text", "") or "")
    structured = getattr(output, "structured_json", None)
    if structured:
        text = f"{text}\n\n{structured}".strip()
    failed = bool(getattr(output, "is_error", False))
    return ToolResult(
        not failed, content=text if not failed else None, error=text if failed else None, image_data=images or None
    )


def _impl(tool_ctx, **kwargs):
    config = _config(tool_ctx)
    if not config.get("enabled", False):
        return ToolResult(False, error="电脑控制当前已关闭，请在系统设置 → 电脑控制中启用。")
    action = str(kwargs.get("action") or "")
    if action not in _ACTIONS:
        return ToolResult(False, error="不支持的 action，请先调用 discover 查看用法。")
    args = kwargs.get("arguments")
    args = dict(args) if isinstance(args, dict) else {}
    name = _ACTIONS[action]
    if action == "call":
        name = str(kwargs.get("tool_name") or "").strip()
        if not name:
            return ToolResult(False, error="action='call' 需要 tool_name。")
    if action == "right_click":
        args.setdefault("button", "right")
    elif action == "double_click":
        args.setdefault("click_count", 2)
    if name == "get_desktop_state" and config.get("capture_scope", "window") != "desktop":
        return ToolResult(False, error="当前截图范围仅允许指定应用窗口，请改用 get_state。")
    if name == "run_steps":
        steps = args.get("steps")
        try:
            limit = max(1, min(30, int(config.get("max_steps", 12))))
        except ValueError, TypeError:
            limit = 12
        if not isinstance(steps, list) or not steps:
            return ToolResult(False, error="run_steps 需要非空 steps 数组。")
        if len(steps) > limit:
            return ToolResult(False, error=f"本批有 {len(steps)} 个动作，超过设置的 {limit} 步上限。")
    try:
        if action == "discover":
            raw = _run(lambda driver: driver.list_tools_json())
            return ToolResult(True, content=raw)
        return _result(_run_in_session(tool_ctx, name, args))
    except ModuleNotFoundError as exc:
        if exc.name == "cua_driver":
            return ToolResult(
                False, error="当前 DriFox 运行环境没有安装 CUA Driver。请在项目目录完成 uv sync 后重启应用。"
            )
        return ToolResult(False, error=f"电脑控制依赖加载失败：{str(exc)[:500]}")
    except OSError as exc:
        return ToolResult(False, error=f"电脑控制原生驱动加载失败：{str(exc)[:500]}")
    except Exception as exc:  # noqa: BLE001
        return ToolResult(False, error=f"电脑控制失败：{str(exc)[:500]}")


def register(registry):
    registry.register(
        "computer_use",
        _SCHEMA,
        impl=_impl,
        danger="dangerous",
        icon="computer",
        cn_name="电脑控制",
        group="电脑控制",
        description="读取应用窗口和屏幕，并执行电脑操作",
        preview=lambda args: f"电脑控制 · {args.get('action', '')}",
        render_mode="expand",
        metadata={"provides_image": True, "ordered_calls": True},
    )
