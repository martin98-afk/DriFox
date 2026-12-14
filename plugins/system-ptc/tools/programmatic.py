"""本地程序化工具调用。子进程只持有 JSON 工具接口，不接收任何 Python 宿主对象。"""

import json
import multiprocessing
import re
import runpy
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.tools.result import ToolResult

_LEGACY = dict.fromkeys(("read", "list", "glob", "grep"), "plugin:system-core")
_RUNTIME = str(Path(__file__).resolve().parents[1] / "runtime.py")
_MAX_CALLS = 128
_MAX_QUERIES = 256
_PARALLELISM = 8
_DEFAULT_OUTPUT = 32 * 1024
_MAX_OUTPUT = 80 * 1024
_BUDGET_LINE = re.compile(r"//\s*(timeout_ms|max_output_tokens)\s*[:=]\s*(\d+)")
_SCHEMA = {
    "type": "function",
    "function": {
        "name": "programmatic",
        "description": (
            "选择规则：单步直调；2+ 个只读操作、先搜再读、跨文件汇总或连续翻页时，一次用本工具编排。"
            "脚本可串联 glob/grep → read、outline → symbols，或循环 next_offset/next_startline。"
            "只返回最后一次 emit(value)，最多 128 个子调用；失败结果含 ok=false，继续前先判空。"
            "开头注释可设 // timeout_ms: 90000, max_output_tokens: 12000 覆盖默认预算。"
            "tools.names() 列候选，tools.schema(name) 查参数，tools.search(q) 按关键词搜工具。"
            "tools.call(name,args) 返回 {ok,error,data,text?}，tools.require(name,args) 或 tools.xxx(args) 失败抛错，可 try/catch。"
            "权限拒绝、取消和超限强制停止；Hook 拦截可跳过。"
            "只读并发用 Promise.all + tools.defer；写入和有顺序依赖的调用串行。已知工具直接调用，未知时再查询 names/schema/search。"
            "权限拒绝、取消和超限会终止脚本，禁止递归和 Node。"
            "tools.glob({pattern,path?,offset?,limit?,include_hidden?,max_entries?})、tools.list({path?,offset?,limit?}) 返回 {items,next_offset}；"
            "tools.read({path,mode?,symbols?,startline?,endline?}) 返回 {text,next_startline,ref?}，range 默认 500 行；"
            "tools.grep({pattern,path?,include?,files_only?,max_matches?,max_files?}) 返回 {text}，大目录请同时限定 path/include/max_files。"
            "例：const xs=tools.glob({pattern:'**/*.py',limit:20}).items; const rs=await Promise.all(xs.map(path=>tools.defer('read',{path}))); emit(rs);"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "同步 JS 函数体；必须用 emit 输出，可使用循环、数组方法和 JSON",
                },
                "description": {"type": "string", "description": "说明本次编排目的，明确写入、命令或外部操作"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 120, "description": "秒，默认 20"},
            },
            "required": ["code", "description"],
            "additionalProperties": False,
        },
    },
}


def _normalize(name, args):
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


def _request(op, name, args, dispatch, describe, deadline, lookup):
    if not isinstance(args, dict) or (op != "names" and (not isinstance(name, str) or not name)):
        return {"ok": False, "code": "arguments", "error": "需要工具名和对象参数", "data": None}
    try:
        if op == "call":
            if not describe:
                if name not in _LEGACY:
                    raise PermissionError("旧宿主仅支持四个只读工具")
                _normalize(name, args)
            value = dispatch(name, args, deadline)
        elif op == "search":
            if not describe:
                raise PermissionError("当前宿主未提供工具搜索")
            value = describe(None, name)
        elif describe:
            value = describe(name if op == "schema" else None)
        elif op == "names":
            value = sorted(_LEGACY)
        else:
            raise PermissionError("当前宿主未提供工具定义查询")
        return {"ok": True, "value": value}
    except PermissionError as exc:
        # 未注册的拼写错误可恢复；真实工具、MCP、转发器的授权失败始终终止。
        if not lookup or name in _LEGACY or not name or name.startswith("mcp__") or lookup(name):
            raise
        if str(exc) != f"子工具不可用：{name}":
            raise
        return {"ok": False, "code": "unavailable", "error": str(exc), "data": None}
    except ValueError as exc:
        # 旧宿主把执行阶段的目标换代也包装成 ValueError；此类拒绝不可恢复。
        if "审批期间" in str(exc) and "已变更" in str(exc):
            raise PermissionError(str(exc)) from exc
        code = "scan_limit" if "[scan_limit]" in str(exc) else "tool_error"
        return {"ok": False, "code": code, "error": str(exc)[:500], "data": None}


def _parallel(jobs, lookup, run):
    # 先检查整批，再启动任务；不接受转发、交互工具或未声明并行安全的实现。
    planned = []
    for job in jobs:
        name = job.get("name") if isinstance(job, dict) else None
        entry = lookup(name) if lookup and isinstance(name, str) else None
        if (
            not entry
            or entry.danger != "safe"
            or entry.metadata.get("ptc_parallel") is not True
            or any(entry.metadata.get(k) for k in ("resolve_call", "nested_tools", "interactive", "ordered_calls"))
        ):
            raise PermissionError(f"工具不允许并行：{name}")
        planned.append((entry, job.get("args", {})))

    def execute(item):
        entry, args = item
        if lookup(entry.name) is not entry:
            raise PermissionError("并行工具已变更")
        return run("call", entry.name, args)

    with ThreadPoolExecutor(max_workers=_PARALLELISM, thread_name_prefix="ptc") as pool:
        yield from pool.map(execute, planned, buffersize=_PARALLELISM)


_UNKNOWN_NAME = re.compile(r"([A-Za-z_$][\w$]*) is not defined")
_NOT_FUNCTION = re.compile(r"not a function")
_UNDEFINED_ACCESS = re.compile(r"[Cc]annot read propert|undefined is not an object|null is not an object|of undefined|of null")

def _with_hint(message, lookup):
    """把常见脚本错误翻译成下一步动作，原错误保留在后。"""
    match = _UNKNOWN_NAME.search(message)
    if match:
        name = match.group(1)
        if lookup and lookup(name):
            return f"提示：调用工具写成 tools.{name}(args)，工具名里的 - 用 _ 代替。\n{message}"
        return f"提示：{name} 未定义；用 tools.search('{name}') 确认工具名，或 tools.names() 列全部。\n{message}"
    if _NOT_FUNCTION.search(message):
        return f"提示：检查函数名和返回值结构；tools.schema(name) 查参数。\n{message}"
    if _UNDEFINED_ACCESS.search(message):
        return f"提示：对象为 undefined，先判空再取属性；tools.call 的结果先看 ok 字段。\n{message}"
    return message

def _run_batch(jobs, lookup, run):
    """defer 批量：并行安全工具并发，其余按序串行，结果顺序与入参一致。"""
    results = [None] * len(jobs)
    parallel_index = []
    for index, job in enumerate(jobs):
        name = job.get("name") if isinstance(job, dict) else None
        entry = lookup(name) if lookup and isinstance(name, str) else None
        if (
            entry
            and entry.danger == "safe"
            and entry.metadata.get("ptc_parallel") is True
            and not any(entry.metadata.get(k) for k in ("resolve_call", "nested_tools", "interactive", "ordered_calls"))
        ):
            parallel_index.append(index)
        else:
            results[index] = run("call", name, job.get("args", {}) if isinstance(job, dict) else {})
    if parallel_index:
        def execute(index):
            job = jobs[index]
            return run("call", job["name"], job.get("args", {}))

        with ThreadPoolExecutor(max_workers=min(_PARALLELISM, len(parallel_index)), thread_name_prefix="ptc") as pool:
            for index, value in zip(parallel_index, pool.map(execute, parallel_index)):
                results[index] = value
    return results

def _serve(pipe, dispatch, cancelled, deadline, describe=None, lookup=None):
    remaining = 8 * 1024 * 1024
    calls = queries = 0
    artifacts = []
    images = []
    todos = None

    def check():
        if cancelled():
            raise InterruptedError("程序已取消")
        if time.monotonic() >= deadline:
            raise TimeoutError("程序执行超时")

    def run(op, name, args):
        check()
        return _request(op, name, args, dispatch, describe, deadline, lookup)

    def encode(reply):
        nonlocal remaining, todos
        check()
        data = json.dumps(reply, ensure_ascii=False, allow_nan=False).encode()
        remaining -= len(data)
        if len(data) > 1024 * 1024 or remaining < 0:
            raise ValueError("工具结果过大（单次 1 MiB，累计 8 MiB），请缩小读取范围")
        value = reply.get("value")
        if isinstance(value, dict) and describe:
            artifacts.extend(value.get("artifacts") or [])
            if "todos" in value:
                todos = value["todos"]
        return data

    while True:
        check()
        if not pipe.poll(0.05):
            continue
        frame = pipe.recv_bytes(2 * 1024 * 1024 + 1)
        payload = frame[1:].decode()
        if frame.startswith(b"!"):
            raise ValueError(_with_hint(payload, lookup))
        if frame.startswith(b"#"):
            images.append(json.loads(payload))
            continue
        if frame.startswith(b"="):
            if len(frame) > 32769:
                raise ValueError("输出超过 32 KiB")
            json.loads(payload)
            return ToolResult(
                True,
                content=payload,
                data={"calls": calls, "queries": queries},
                artifacts=artifacts or None,
                image_data=images or None,
                todos=todos,
            )
        if not frame.startswith(b"?"):
            raise ValueError("无效的子调用")
        message = json.loads(payload)
        if not isinstance(message, list) or len(message) != 3:
            raise ValueError("仅允许通过 tools 接口发起调用")
        op, name, args = message
        if op in ("names", "schema", "search"):
            queries += 1
            if queries > _MAX_QUERIES:
                raise ValueError(f"超过 {_MAX_QUERIES} 次查询上限")
            data = encode(run(op, name, args))
        elif op in ("call", "parallel", "defer"):
            jobs = args.get("jobs") if op in ("parallel", "defer") and isinstance(args, dict) else None
            if op in ("parallel", "defer") and (not isinstance(jobs, list) or not jobs):
                raise ValueError("并行需要非空调用数组")
            calls += len(jobs) if jobs else 1
            if calls > _MAX_CALLS:
                raise ValueError(f"超过 {_MAX_CALLS} 次调用上限")
            if jobs and op == "parallel":
                data = b"[" + b",".join(encode(item) for item in _parallel(jobs, lookup, run)) + b"]"
            elif jobs:
                data = encode({"ok": True, "value": _run_batch(jobs, lookup, run)})
            else:
                data = encode(run(op, name, args))
        else:
            raise ValueError("无效的接口")
        pipe.send_bytes(data)


def _script_budget(code):
    """脚本开头注释可覆盖预算：// timeout_ms: 90000, max_output_tokens: 12000。"""
    budget = {}
    for line in code.splitlines()[:3]:
        if not line.strip().startswith("//"):
            continue
        for key, value in _BUDGET_LINE.findall(line):
            budget[key] = int(value)
    return budget

def _impl(tool_ctx, code, description, timeout=20):
    if not isinstance(code, str) or not code.strip() or len(code.encode()) > 131072:
        return ToolResult(False, error="请提供不超过 128 KiB 的程序")
    if type(timeout) is not int or not 1 <= timeout <= 120:
        return ToolResult(False, error="timeout 必须为 1–120 秒的整数")
    budget = _script_budget(code)
    if 1000 <= budget.get("timeout_ms", 0) <= 120000:
        timeout = max(1, min(120, (budget["timeout_ms"] + 999) // 1000))
    output_limit = _DEFAULT_OUTPUT
    if 1 <= budget.get("max_output_tokens", 0) <= 20000:
        output_limit = min(_MAX_OUTPUT, budget["max_output_tokens"] * 4)
    dispatch = tool_ctx.get("dispatch_tool") or tool_ctx.get("dispatch_readonly")
    if not dispatch:
        return ToolResult(False, error="当前执行环境未接入主会话审批，不能执行本地 PTC")
    pool = tool_ctx.get("capabilities")
    api = pool["tool.read"]() if pool is not None and "tool.read" in pool else None
    lookup = api["get"] if api else None
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    # 动态加载的插件模块不可按名称重新导入，用标准库入口加载固定的插件脚本。
    proc = ctx.Process(
        target=runpy.run_path,
        args=(_RUNTIME, {"pipe": child, "program": code, "output_limit": output_limit}, "__ptc__"),
        daemon=True,
    )
    try:
        proc.start()
        child.close()
        return _serve(
            parent,
            dispatch,
            tool_ctx["is_cancelled"],
            time.monotonic() + timeout,
            tool_ctx.get("describe_tools"),
            lookup,
        )
    except EOFError:
        return ToolResult(False, error="本地 PTC 进程异常退出")
    except Exception as exc:
        return ToolResult(False, error=f"本地 PTC：{str(exc)[:800]}")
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
        icon="programmatic",
        cn_name="本地程序化调用",
        group="工具编排",
        description="按当前会话权限编排工具，每步分别检查权限",
        preview=lambda args: args.get("description", ""),
        metadata={
            "nested_tools": _LEGACY,
            "nested_mode": "session",
            "normalize_nested_args": _normalize,
            "nested_forwarder": "tool_execute",
            "ordered_calls": True,
        },
    )
