# -*- coding: utf-8 -*-
"""用 CUA Driver SDK 提供完整的电脑控制 MCP 工具。"""

from __future__ import annotations
import atexit
import asyncio
import hashlib
import json
import threading
import uuid
import logging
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
    "right_click": "right_click",
    "type_text": "type_text",
    "press_key": "press_key",
    "hotkey": "hotkey",
    "scroll": "scroll",
    "drag": "drag",
    "set_value": "set_value",
    "verify": "verify_state",
    "run_steps": "run_steps",
    "run_script": "run_script",
    "get_guide": "get_guide",
    "launch_app": "launch_app",
    "kill_app": "kill_app",
    "bring_to_front": "bring_to_front",
    "set_window_frame": "set_window_frame",
    "invoke_menu": "invoke_menu",
    "clipboard_read": "clipboard_read",
    "clipboard_write": "clipboard_write",
    "call": None,
}

# Keep the driver arguments visible to the model. A generic `arguments: object`
# hid every required field from tool planning and caused malformed calls.
_PROPERTIES = {
    "action": {
        "type": "string",
        "enum": list(_ACTIONS),
        "description": "通常先 list_windows，再用返回的 pid 和 window_id 调 get_state。",
    },
    "tool_name": {"type": "string", "description": "action='call' 时的 CUA Driver 工具名，可获取完整原始结果。"},
    "arguments": {"type": "object", "description": "可选的原生参数对象，与下方同名参数合并。"},
    "app": {"type": "string", "description": "应用名、bundle id 或窗口标题片段。"},
    "bundle_id": {"type": "string", "description": "launch_app 的精确应用 bundle id。"},
    "name": {"type": "string", "description": "应用名或绝对 .app 路径。"},
    "pid": {"type": "integer", "description": "目标进程 ID。get_state 需要 pid 和 window_id。"},
    "window_id": {"type": "integer", "description": "list_windows 返回的目标窗口 ID。"},
    "window": {"type": "string", "description": "目标窗口标题片段。"},
    "on_screen_only": {"type": "boolean", "description": "list_windows 仅返回当前屏幕空间中的窗口。"},
    "element_token": {"type": "string", "description": "get_state 元素树中的完整 element_token。"},
    "x": {"type": "number", "description": "截图坐标系中的 X。按元素操作优先使用 element_token。"},
    "y": {"type": "number", "description": "截图坐标系中的 Y。按元素操作优先使用 element_token。"},
    "from_x": {"type": "number", "description": "drag 起点 X。"},
    "from_y": {"type": "number", "description": "drag 起点 Y。"},
    "to_x": {"type": "number", "description": "drag 终点 X。"},
    "to_y": {"type": "number", "description": "drag 终点 Y。"},
    "text": {"type": "string", "description": "type_text 要输入的内容。"},
    "key": {"type": "string", "description": "press_key 使用的单个按键名。"},
    "keys": {"type": "array", "items": {"type": "string"}, "description": "hotkey 组合键，如 ['cmd','s']。"},
    "direction": {"type": "string", "enum": ["up", "down", "left", "right"], "description": "scroll 方向。"},
    "amount": {"type": "integer", "description": "滚轮刻度或键盘重复次数。"},
    "by": {"type": "string", "enum": ["line", "page"], "description": "scroll 的步进方式。"},
    "query": {"type": "string", "description": "筛选窗口元素树的关键词。"},
    "since": {"type": "string", "description": "重读时传上次 snapshot_id 或 latest 获取变化。"},
    "include_screenshot": {"type": "boolean", "description": "窗口读取是否返回截图，默认 true。"},
    "include_accessibility_tree": {"type": "boolean", "description": "窗口读取是否返回辅助功能元素树，默认 true。"},
    "max_elements": {"type": "integer", "minimum": 1, "description": "元素树最大节点数。"},
    "max_depth": {"type": "integer", "minimum": 1, "description": "元素树最大深度。"},
    "tree_format": {"type": "string", "enum": ["markdown", "elements", "both"], "description": "元素树呈现格式。"},
    "capture_id": {"type": "string", "description": "截图返回的 capture_id，用于精确坐标映射。"},
    "ui_tree_revision": {"type": "integer", "description": "读取界面后返回的 ui_tree_revision，用于避免过期元素操作。"},
    "delivery_mode": {
        "type": "string",
        "enum": ["background", "foreground"],
        "description": "默认后台操作；控件不响应后台操作时再试前台。",
    },
    "post_action_wait": {
        "type": "string",
        "enum": ["default", "none"],
        "description": "动作后等待窗口变化；只能传 default 或 none。",
    },
    "scope": {"type": "string", "enum": ["window", "desktop"], "description": "坐标操作目标范围。"},
    "button": {"type": "string", "enum": ["left", "right", "middle"], "description": "click 或 drag 的鼠标键。"},
    "count": {"type": "integer", "description": "click 的点击次数。"},
    "modifier": {"type": "array", "items": {"type": "string"}, "description": "鼠标操作时按住的修饰键。"},
    "modifiers": {"type": "array", "items": {"type": "string"}, "description": "按键时的修饰键。"},
    "value": {"type": "string", "description": "set_value 写入的控件值。"},
    "steps": {
        "type": "array",
        "items": {"type": "object"},
        "description": "run_steps 顺序执行的动作，每项含 tool 和 args。",
    },
    "observe": {"type": "object", "description": "run_steps 结束后的读取参数，可用 include_screenshot:true 返回截图。"},
    "delay_ms": {"type": "integer", "description": "run_steps 动作间隔，毫秒。"},
    "foreground_fallback": {"type": "boolean", "description": "后台动作失败时允许前台重试。"},
    "expect": {"type": "array", "items": {"type": "object"}, "description": "verify_state 的结构化断言。"},
    "stable_samples": {"type": "integer", "description": "校验需要连续满足的采样次数。"},
    "timeout_ms": {"type": "integer", "description": "有界等待的超时毫秒数。"},
    "script": {
        "type": "string",
        "description": "run_script 的异步 JavaScript 函数体，使用 await cua.* 并 return 结果。",
    },
    "max_calls": {"type": "integer", "description": "run_script 最大驱动调用数。"},
    "topic": {"type": "string", "description": "get_guide 的主题，如 overview、workflow、actions。"},
    "urls": {"type": "array", "items": {"type": "string"}, "description": "launch_app 打开时传入的 URL 或文件路径。"},
    "additional_arguments": {"type": "array", "items": {"type": "string"}, "description": "launch_app 的其他参数。"},
    "creates_new_application_instance": {"type": "boolean", "description": "要求应用启动独立实例。"},
    "width": {"type": "number", "description": "窗口新宽度。"},
    "height": {"type": "number", "description": "窗口新高度。"},
    "include_text": {"type": "boolean", "description": "clipboard_read 是否读取剪贴板文本。"},
    "file_path": {"type": "string", "description": "clipboard_write 要写入的绝对文件路径。"},
    "image_path": {"type": "string", "description": "clipboard_write 要写入的绝对图片路径。"},
}
_SCHEMA = {
    "type": "function",
    "function": {
        "name": "computer_use",
        "description": (
            "控制当前电脑上的应用。每次调用都可直接使用下方对应参数，不必先调用 discover。"
            "已知应用时直接 list_windows(app=应用名)，再用 get_state(pid,window_id) 读取目标。"
            "窗口异常小或尺寸校验失败时，在允许前置时先 bring_to_front 后重读，不要反复缩放或用 shell 排查。"
            "查找文字优先 query + include_screenshot=false，重读可用 since='latest'，无需重复列窗口。"
            "根据最新元素树中的完整 element_token 操作，或在缺少可访问元素时使用窗口截图坐标。"
            "截图缩放时使用返回的 capture_id 保证坐标映射正确。"
            "连续确定动作优先一次 run_steps(steps=[{tool,args},...], observe={...})，同批不会被其他会话穿插。"
            "有条件分支或循环时用 run_script。确认目标后再输入，多个标签共享桌面。"
            "关键操作后读取变化或 verify。对 Electron/Chromium 等不响应后台输入的界面，"
            "可在返回明确拒绝后改用 delivery_mode='foreground'。"
            "discover 仅返回精简用法，get_guide 可按需读取驱动说明。"
            "action='call' 保留用于调用 CUA Driver 清单中的高级工具。"
            "kill_app 会强制结束进程并丢失未保存内容，请先在应用内选择退出。"
        ),
        "parameters": {
            "type": "object",
            "properties": _PROPERTIES,
            "required": ["action"],
            "additionalProperties": False,
        },
    },
}

_driver = None
_lock = threading.RLock()
_sessions: OrderedDict[str, bool | None] = OrderedDict()
_MAX_SESSIONS = 128
# CUA Driver binds named sessions to the SDK transport that created them.
# Plugin hot reload creates a new transport while the daemon may retain old labels.
_TRANSPORT_GENERATION = uuid.uuid4().hex[:12]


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


def _session_name(tool_ctx, capture_scope):
    raw = str(tool_ctx.get("session_id") or tool_ctx.get("call_id") or "default")
    source = json.dumps([_TRANSPORT_GENERATION, tool_ctx.get("window_id"), raw, capture_scope])
    digest = hashlib.sha256(source.encode("utf-8", errors="replace")).hexdigest()[:20]
    return f"dfx-{digest}"


def _publish(key, phase, **data):
    """只投递到插件自己的队列。无 UI、卸载及退出时不创建注册表或阻塞执行。"""
    if not key:
        return
    try:
        from app.plugins.registries.ui_plugin_registry import UIPluginRegistry

        registry = UIPluginRegistry._instance
        service = registry and registry.get_service("system-computer-use.progress")
        if service:
            service.updated.emit(key, phase, data)
    except Exception:
        logging.getLogger(__name__).debug("操作小窗不可用", exc_info=True)


def _turn_event(event, ctx):
    if event == "start":
        ctx["local"]["turn"] = ctx["turn_id"]
    elif event in ("finish", "abort"):
        key = ctx["local"].pop("progress", None)
        _publish(key, "closed", failed=bool(ctx.get("error")), cancelled=event == "abort")


def _progress_key(ctx, config):
    local = ctx.get("turn_local")
    if not (local and local.get("turn") and ctx.get("window_id") and ctx.get("session_id")):
        return None
    if not config.get("show_progress", True):
        _publish(local.pop("progress", None), "hide")
        return None
    key = (ctx["window_id"], ctx["session_id"], local["turn"])
    local["progress"] = key
    return key


async def _cursor(driver, session, enabled):
    """沿用驱动的动效和减弱动态效果偏好。指示层不可用时不重放业务操作。"""
    try:
        from cua_driver import SetAgentCursorBadgeInput, SetAgentCursorEnabledInput

        result = await driver.set_agent_cursor_enabled(SetAgentCursorEnabledInput(session=session, enabled=enabled))
        if not result.is_error and enabled:
            result = await driver.set_agent_cursor_badge(
                SetAgentCursorBadgeInput(session=session, show_session_label=True)
            )
        if result.is_error:
            logging.getLogger(__name__).debug("驱动未启用光标提示")
    except Exception:
        logging.getLogger(__name__).debug("驱动不支持光标提示", exc_info=True)


def _run_in_session(tool_ctx, tool_name, arguments, capture_scope, show_cursor):
    from cua_driver import CaptureScope, StartSessionInput

    session = _session_name(tool_ctx, capture_scope)
    driver_scope = CaptureScope.DESKTOP if capture_scope == "desktop" else CaptureScope.WINDOW

    async def invoke(driver):
        if session not in _sessions:
            await driver.start_session(
                StartSessionInput(
                    session=session,
                    capture_scope=driver_scope,
                    cursor_theme=None,
                    cursor_motion=None,
                    cursor_badge=None,
                )
            )
            _sessions[session] = None
        if _sessions[session] != show_cursor:
            await _cursor(driver, session, show_cursor)
            _sessions[session] = show_cursor
        _sessions.move_to_end(session)
        while len(_sessions) > _MAX_SESSIONS:
            _sessions.popitem(last=False)
        if _cancelled(tool_ctx):
            raise InterruptedError("已取消")
        payload = dict(arguments)
        payload["session"] = session
        return await driver.call_tool(tool_name, json.dumps(payload, ensure_ascii=False))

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


def _compact(name, text, payload):
    # 仅对已知成功结果消除重复表示。保留校验信息、坐标映射和完整元素文本。
    if name in ("list_apps", "list_windows"):
        field = "apps" if name == "list_apps" else "windows"
        rows = payload.get(field)
        if isinstance(rows, list) and all(isinstance(row, dict) for row in rows):
            keys = (
                ("name", "bundle_id", "pid", "active", "running", "kind")
                if field == "apps"
                else ("app_name", "pid", "window_id", "title", "bounds", "is_on_screen", "on_current_space", "z_index")
            )
            if not rows:
                return text
            payload[field] = [{k: row[k] for k in keys if k in row} for row in rows]
            return text.splitlines()[0] if text.startswith(("✅ Found", "Found ")) else text
    state = _state(payload)
    tree = state.get("tree_markdown")
    if name in ("get_window_state", "run_steps") and isinstance(tree, str) and tree and tree in text:
        del state["tree_markdown"]
    if name == "set_window_frame" and payload.get("effect") == "unverifiable":
        text += "\n尺寸未确认。若允许切到前台，优先 bring_to_front 后读取目标窗口，不要重复调整。"
    return text


def _state(payload):
    observation = payload.get("observation")
    state = observation.get("state") if isinstance(observation, dict) else None
    return state if isinstance(state, dict) else payload


def _payload(output):
    try:
        value = json.loads(getattr(output, "structured_json", None) or "{}")
        return value if isinstance(value, dict) else {}
    except ValueError, TypeError, RecursionError:
        return {}


def _result(output, name="", payload=None):
    images = [
        {"mime": item.mime_type, "data": item.data_base64}
        for item in (getattr(output, "images", None) or [])
        if getattr(item, "data_base64", "")
    ]
    text = str(getattr(output, "text", "") or "")
    structured = getattr(output, "structured_json", None)
    failed = bool(getattr(output, "is_error", False))
    if structured:
        if (
            payload
            and name in {"list_apps", "list_windows", "run_steps", "get_window_state", "set_window_frame"}
            and not failed
            and payload.get("ok") is not False
        ):
            text = _compact(name, text, payload)
            structured = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        text = f"{text}\n\n{structured}".strip()
    return ToolResult(
        not failed, content=text if not failed else None, error=text if failed else None, image_data=images or None
    )


def _discovery_summary(config):
    return json.dumps(
        {
            "access_scope": config.get("capture_scope", "window"),
            "desktop_capture_available": config.get("capture_scope", "window") == "desktop",
            "workflow": [
                "先 list_windows(app='Google Chrome')，从结果选当前空间中可见且尺寸合理的窗口。",
                "get_state 必须传该窗口的 pid 和 window_id。",
                "click(element_token=...) or click(x=..., y=...)、type_text、hotkey、scroll、drag",
                "run_steps(steps=[...], observe={include_screenshot:true})",
                "run_script(script='const app = await cua.getApp(...); ...')",
                "verify(pid=..., window_id=..., expect=[...])",
            ],
            "actions": sorted(name for name in _ACTIONS if name not in {"discover", "call"}),
            "details": {
                "click": "支持完整 element_token 或最新截图坐标 x/y。",
                "get_state": "需要 pid 和 window_id。默认同时返回元素树与截图。",
                "run_steps": "每项为 {tool, args}，最多执行设置页限制的步数。",
                "run_script": "驱动隔离 JS 环境，支持循环、条件判断、cua.getApp、app.getState、app.query、app.click、app.typeText、app.verify 和 cua.call。",
                "coordinates": "窗口坐标对应 get_state 截图；整桌面坐标对应 get_desktop_state 截图。",
                "permissions": "若驱动要求授权，请按其返回内容完成当前会话授权，不要循环重试。",
                "desktop_capture": "get_desktop_state 只在电脑控制设置的访问范围为「整个桌面」时可用。",
                "post_action_wait": "只接受 default 或 none，不要传秒数。",
            },
        },
        ensure_ascii=False,
    )


def _cancelled(ctx):
    check = ctx.get("is_cancelled")
    return callable(check) and check()


def _execute(ctx, config, name, args, raw):
    key = _progress_key(ctx, config)
    scope = config.get("capture_scope", "window")
    steps = args.get("steps") if name == "run_steps" else []
    # 不向 UI 传递输入内容、脚本、剪贴板或完整参数。
    info = dict(
        action=name,
        target=(args.get("pid"), args.get("window_id")),
        steps=[s.get("tool") for s in steps if isinstance(s, dict)],
    )
    queued = not _lock.acquire(blocking=False)
    if queued:
        _publish(key, "queued", **info)
        while not _lock.acquire(timeout=0.1):
            if _cancelled(ctx):
                _publish(key, "hide")
                return ToolResult(False, error="排队操作已取消")
    try:
        # 排队期间用户可能关闭控制或缩小范围。
        if queued:
            config = _config(ctx)
        if (
            _cancelled(ctx)
            or not config.get("enabled")
            or scope != config.get("capture_scope", "window")
            or len(steps) > _step_limit(config)
        ):
            _publish(key, "hide")
            return ToolResult(False, error="操作已取消或设置已更改，请重新检查目标")
        if not config.get("show_progress", True):
            _publish(key, "hide")
            key = None
        _publish(key, "running", **info)
        output = _run_in_session(ctx, name, args, scope, bool(config.get("show_cursor", True)))
        payload = _payload(output)
        result = _result(output, "" if raw else name, payload if not raw else None)
        state = _state(payload)
        preview = bool(config.get("show_preview")) and scope == "window"
        frame = None
        if key and preview and name in ("get_window_state", "run_steps") and result.image_data:
            frame = result.image_data[-1]["data"]
        _publish(
            key,
            "waiting",
            failed=not result.success or payload.get("ok") is False,
            uncertain=payload.get("effect") == "unverifiable",
            executed=payload.get("executed"),
            app=state.get("app_name"),
            preview=preview,
            frame=frame,
        )
        return result
    except Exception:
        _publish(key, "waiting", failed=True)
        raise
    finally:
        _lock.release()


def _step_limit(config):
    try:
        return max(1, min(30, int(config.get("max_steps", 12))))
    except ValueError, TypeError:
        return 12


def _impl(tool_ctx, **kwargs):
    config = _config(tool_ctx)
    if not config.get("enabled", False):
        return ToolResult(False, error="电脑控制当前已关闭，请在系统设置 → 电脑控制中启用。")
    action = str(kwargs.get("action") or "")
    if action not in _ACTIONS:
        return ToolResult(False, error="不支持的 action，请先调用 discover 查看用法。")
    nested_args = kwargs.get("arguments")
    args = dict(nested_args) if isinstance(nested_args, dict) else {}
    args.update({key: value for key, value in kwargs.items() if key not in {"action", "tool_name", "arguments"}})
    name = _ACTIONS[action]
    if action == "call":
        name = str(kwargs.get("tool_name") or "").strip()
        if not name:
            return ToolResult(False, error="action='call' 需要 tool_name。")
    if name == "get_desktop_state" and config.get("capture_scope", "window") != "desktop":
        return ToolResult(False, error="当前截图范围仅允许指定应用窗口，请改用 get_state。")
    if name == "run_steps":
        steps = args.get("steps")
        limit = _step_limit(config)
        if not isinstance(steps, list) or not steps:
            return ToolResult(False, error="run_steps 需要非空 steps 数组。")
        if len(steps) > limit:
            return ToolResult(False, error=f"本批有 {len(steps)} 个动作，超过设置的 {limit} 步上限。")
    try:
        if action == "discover":
            return ToolResult(True, content=_discovery_summary(config))
        return _execute(tool_ctx, config, name, args, action == "call")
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
        metadata={"provides_image": True, "ordered_calls": True, "session_event": _turn_event, "cancellable": True},
    )
