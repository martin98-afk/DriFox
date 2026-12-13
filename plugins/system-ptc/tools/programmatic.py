"""本地程序化工具调用。子进程只有四个同步只读接口，不接收任何 Python 宿主对象。"""

import json
import multiprocessing
import runpy
import time
from pathlib import Path

from app.tools.result import ToolResult

_TARGETS = dict.fromkeys(("read", "list", "glob", "grep"), "plugin:system-core")
_RUNTIME = str(Path(__file__).resolve().parents[1] / "runtime.py")
_MAX_CALLS = 128
_SCHEMA = {
    "type": "function",
    "function": {
        "name": "programmatic",
        "description": (
            "本地 PTC：多文件统计、条件筛选、依赖上一步结果时用同步 JavaScript，只返回最后一次 emit(value)。"
            "简单读取直接用普通工具。无 Node、网络、异步或文件 API。仅主会话可用，每次最多 128 个只读调用。"
            "tools.glob({pattern,path?,offset?,limit?})、tools.list({path?,offset?,limit?}) 返回 {items,next_offset}；"
            "tools.read({path,startline?,endline?}) 返回 {text,next_startline}，默认 500 行，续页字段为 null 表示结束；"
            "tools.grep({pattern,path?,include?,files_only?,max_matches?}) 返回 {text}。"
            "例：const xs=tools.glob({pattern:'**/*.py',limit:20}).items; emit(xs.filter(x=>x.includes('test')));"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "同步 JS 函数体；必须用 emit 输出，可使用循环、数组方法和 JSON",
                },
                "description": {"type": "string", "description": "一句话说明本次统计或筛选目的"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 60, "description": "秒，默认 20"},
            },
            "required": ["code", "description"],
            "additionalProperties": False,
        },
    },
}


def _serve(pipe, dispatch, cancelled, deadline):
    remaining = 8 * 1024 * 1024
    calls = 0
    while True:
        if cancelled():
            raise InterruptedError("程序已取消")
        if time.monotonic() >= deadline:
            raise TimeoutError("程序执行超时")
        if not pipe.poll(0.05):
            continue
        frame = pipe.recv_bytes(65537)
        payload = frame[1:].decode()
        if frame.startswith(b"!"):
            raise ValueError(payload)
        if frame.startswith(b"="):
            if len(frame) > 32769:
                raise ValueError("输出超过 32 KiB")
            json.loads(payload)
            return ToolResult(True, content=payload, data={"calls": calls})
        if not frame.startswith(b"?"):
            raise ValueError("无效的子调用")
        name, args = json.loads(payload)
        if not isinstance(name, str) or name not in _TARGETS or not isinstance(args, dict):
            raise PermissionError("仅允许 read/list/glob/grep，参数必须为对象")
        calls += 1
        if calls > _MAX_CALLS:
            raise ValueError(f"超过 {_MAX_CALLS} 次调用上限")
        if name == "read":
            start = args.get("startline", 1)
            end = args.get("endline")
            if (
                type(start) is not int
                or start < 1
                or (end is not None and (type(end) is not int or not start <= end < start + 500))
            ):
                raise ValueError("read 每次限 1–500 行，请使用 next_startline")
        if name == "grep":
            limit = args.setdefault("max_matches", 100)
            if type(limit) is not int or not 1 <= limit <= 500:
                raise ValueError("grep 每次限 1–500 处命中")
        value = dispatch(name, args, deadline)
        if cancelled() or time.monotonic() >= deadline:
            raise InterruptedError("子调用已取消或超时")
        data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
        remaining -= len(data)
        if len(data) > 1024 * 1024 or remaining < 0:
            raise ValueError("工具结果过大（单次 1 MiB，累计 8 MiB），请缩小读取范围")
        pipe.send_bytes(data)


def _impl(tool_ctx, code, description, timeout=20):
    if not isinstance(code, str) or not code.strip() or len(code.encode()) > 32768:
        return ToolResult(False, error="请提供不超过 32 KiB 的程序")
    if type(timeout) is not int or not 1 <= timeout <= 60:
        return ToolResult(False, error="timeout 必须为 1–60 秒的整数")
    if not tool_ctx.get("dispatch_readonly"):
        return ToolResult(False, error="当前执行环境未接入主会话审批，不能执行本地 PTC")
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    # 动态加载的插件模块不可按名称重新导入，用标准库入口加载固定的插件脚本。
    proc = ctx.Process(target=runpy.run_path, args=(_RUNTIME, {"pipe": child, "program": code}, "__ptc__"), daemon=True)
    try:
        proc.start()
        child.close()
        return _serve(parent, tool_ctx["dispatch_readonly"], tool_ctx["is_cancelled"], time.monotonic() + timeout)
    except EOFError:
        return ToolResult(False, error="本地 PTC 进程异常退出")
    except Exception as exc:
        return ToolResult(False, error=f"本地 PTC：{str(exc)[:500]}")
    finally:
        child.close()
        parent.close()
        if proc.pid is not None:
            proc.join(0.1)
            if proc.is_alive():
                proc.kill()
                proc.join()
        proc.close()


def register(registry):
    registry.register(
        "programmatic",
        _SCHEMA,
        impl=_impl,
        danger="safe",
        icon="工具",
        cn_name="本地程序化调用",
        group="文件读取",
        description="在独立进程中筛选和汇总只读工具结果",
        preview=lambda args: args.get("description", ""),
        metadata={"nested_tools": _TARGETS, "ordered_calls": True},
    )
