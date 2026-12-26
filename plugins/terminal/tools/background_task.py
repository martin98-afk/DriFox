"""终端插件的后台任务工具。"""

import re
import sys
from pathlib import Path

from app.plugins.sdk import ToolResult, caps_for

# UI 与工具由宿主分别加载，通过插件私有包共享同一进程表。
_plugin_dir = str(Path(__file__).resolve().parents[1])
_added_path = _plugin_dir not in sys.path
if _added_path:
    sys.path.insert(0, _plugin_dir)
try:
    from drifox_terminal.tasks import manager
finally:
    # 私有包已持有自身的搜索路径，不能让终端目录下的 ui 遮蔽其它插件。
    if _added_path and _plugin_dir in sys.path:
        sys.path.remove(_plugin_dir)


def _background_task_impl(tool_ctx, **kwargs):
    window_id = tool_ctx.get("window_id") or tool_ctx.get("team_window_id") or f"session:{tool_ctx.get('session_id') or ''}"
    action = str(kwargs.get("action") or "").strip().lower()
    if action == "start":
        command = kwargs.get("command", "")
        if not command:
            return ToolResult(False, error="action=start 需要 command")
        workspace = Path(tool_ctx.get("workdir") or Path.cwd())
        pool = tool_ctx.get("capabilities")
        if pool is not None and "process.policy" not in pool:
            return ToolResult(False, error="终端插件缺少 process.policy 能力")
        policy = pool["process.policy"] if pool is not None else None
        _, message = manager.start(command, kwargs.get("cwd"), workspace=workspace, policy=policy, window_id=window_id)
        if message.startswith("❌"):
            return ToolResult(False, error=message)
        return ToolResult(True, content=message)
    task_id = kwargs.get("task_id", "")
    if action in ("stop", "logs") and not task_id:
        return ToolResult(False, error=f"action={action} 需要 task_id")
    if action == "stop":
        success, message = manager.stop(task_id, window_id)
        return ToolResult(success, content=message)
    if action == "logs":
        content = manager.get_logs(task_id, kwargs.get("lines", 100), window_id)
        return ToolResult(not content.startswith("❌"), content=content)
    if action == "list":
        return ToolResult(True, content=manager.list_tasks(window_id))
    return ToolResult(False, error=f"未知 action: {action}（支持 start/stop/logs/list）")


_BACKGROUND_TASK_SCHEMA = {
    "type": "function",
    "function": {
        "name": "background_task",
        "description": (
            "后台任务管理。start=后台启动命令，不阻塞对话(开发服务器等)；stop=终止(杀进程树)；"
            "logs=取日志(默认最近 100 行，常用于找端口)；list=列任务与状态。"
            "每项独立终端，可点击预览。重启后记录失效。命令类优先用它，别用 bash 加 & 或 start。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["start", "stop", "logs", "list"],
                    "description": "start=启动；stop=停止；logs=看日志；list=列任务",
                },
                "command": {
                    "type": "string",
                    "description": "action=start：要执行的命令。"
                    + ("Windows 的管道和重定向使用 cmd.exe 语法。" if sys.platform == "win32" else ""),
                },
                "cwd": {"type": "string", "description": "action=start：工作目录，默认项目根"},
                "task_id": {"type": "string", "description": "action=stop/logs：任务 ID(bg_xxxxxxxx)"},
                "lines": {"type": "integer", "description": "action=logs：取最近 N 行，默认 100"},
                "description": {"type": "string", "description": "一句话说明调用意图，例如启动前端开发服务器。"},
            },
            "required": ["action", "description"],
        },
    },
}


def _render_bg_body(result, tool_name, tool_args, success):
    """background_task 完成框渲染闭包：终端风格（任务标识头 + 状态体）"""
    from app.plugins.sdk import global_font_family, html_escape, scale_font_size

    _gf = global_font_family()
    raw = getattr(result, "content", "") or ""
    tool_args = tool_args or {}
    action = str(tool_args.get("action") or "").strip().lower()
    if action == "start":
        cmd = tool_args.get("command", "")
        header = f"background_task start {cmd[:120]}" if cmd else "background_task start"
    elif action == "stop":
        task_id = tool_args.get("task_id", "")
        header = f"background_task stop {task_id}" if task_id else "background_task stop"
    elif action == "logs":
        task_id = tool_args.get("task_id", "")
        lines = tool_args.get("lines", 100)
        header = f"background_task logs {task_id} (last {lines})"
    elif action == "list":
        header = "background_task list"
    else:
        header = "background_task"
    return f"""
    <div style="background:var(--panel-soft);border:1px solid var(--border);border-radius:8px;overflow:hidden;margin:0;">
        <div style="padding:6px 12px;border-bottom:1px solid var(--border);color:var(--text-secondary);word-break:break-word;font-family:'{_gf}',Consolas,monospace;font-size:{scale_font_size(13)}px;">
            <span style="color:var(--text-muted);">$</span> <span style="color:var(--text);">{html_escape(header)}</span>
        </div>
        <pre style="margin:0;padding:10px 12px;background:transparent;color:var(--text);font-family:'{_gf}',Consolas,monospace;font-size:{scale_font_size(13)}px;line-height:1.5;white-space:pre-wrap;word-break:break-word;max-height:520px;overflow-y:auto;">{html_escape(raw)}</pre>
    </div>"""


def _preview(tool_args: dict) -> str:
    tool_args = tool_args or {}
    if description := str(tool_args.get("description") or "").strip():
        return description
    action = str(tool_args.get("action") or "").strip().lower()
    if action == "start":
        cmd = tool_args.get("command", "")
        return f'后台启动 "{cmd[:40]}"' if cmd else "后台启动"
    if action == "stop":
        task_id = tool_args.get("task_id", "")
        return f"停止后台任务 {task_id}" if task_id else "停止后台任务"
    if action == "logs":
        task_id = tool_args.get("task_id", "")
        lines = tool_args.get("lines", 100)
        return f"后台日志 {task_id} (最近 {lines} 行)" if task_id else "后台日志"
    return "后台任务列表"


def _summarize(tool_name, tool_args, tool_content):
    return f"[{tool_name}] {_preview(tool_args)} ({len(tool_content or ''):,} chars)"


def _preview_target(args, result):
    if args.get("action") == "start":
        match = re.search(r"- 任务ID: (bg_[a-f0-9]{8})\b", str(result))
        return match.group(1) if match else None
    return args.get("task_id") if args.get("action") in ("logs", "stop") else None


def _open_preview(task_id):
    workbench = caps_for("window.workbench", plugin="terminal", surface="ui")
    if workbench is None:
        raise RuntimeError("终端插件缺少 window.workbench 能力")
    page = workbench["page"]("terminal")
    if page is not None:
        page.show_task(task_id)


def register(registry):
    registry.register(
        "background_task",
        _BACKGROUND_TASK_SCHEMA,
        impl=_background_task_impl,
        danger="dangerous",
        icon="shell",
        cn_name="后台任务",
        group="终端与后台",
        description="启动/停止/查看后台任务",
        aliases=["BackgroundTask", "background_task"],
        render=_render_bg_body,
        preview=_preview,
        summarize=_summarize,
        metadata={
            "permission_arg": "command",
            "discovery_intent": "background_process",
            "preview_target": _preview_target,
            "open_preview": _open_preview,
            "on_plugin_unload": manager.shutdown,
        },
    )
