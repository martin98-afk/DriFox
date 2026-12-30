"""脚本调用。子进程只持有 JSON 工具接口，不接收任何 Python 宿主对象。"""

import json
import multiprocessing
import os
import re
import runpy
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager, nullcontext
from itertools import count
from threading import Lock
from pathlib import Path

from drifox_zero.sdk import ToolResult

_LEGACY = dict.fromkeys(("read", "list", "glob", "grep"), "plugin:system-core")
_RUNTIME = str(Path(__file__).resolve().parents[1] / "runtime.py")
_MAX_CALLS = 128
_MAX_QUERIES = 256
_PARALLELISM = 8
_DEFAULT_OUTPUT = 32 * 1024
_MAX_OUTPUT = 80 * 1024
_BUDGET_LINE = re.compile(r"(timeout_ms|max_output_tokens)\s*[:=]\s*(\d+)")
_SCHEMA = {
    "type": "function",
    "function": {
        "name": "programmatic",
        "description": (
            "先搜后读、跨文件计算或翻页时用 JS 一次完成。少量独立读取同轮直调 read。无 Node。"
            "code 与 script 二选一。return 或 emit(value) 输出，多个 emit 成数组。"
            "tools.names() 列名，tools.search(q) 检索，tools.schema(name) 查参。tools.read({path}).text 等同步调用失败抛错，"
            "tools.call(name,args) 返回 {ok,data,text,error,code?}。并发只读用 Promise.all 配合 tools.defer(name,args)，"
            "同类批量如 const rs=await tools.batch('read',args.paths.map(path=>({path}))); "
            "return rs.map(r=>r.ok?r.text:r.error); 默认仅安全读取并行，逐项授权，拒绝或超时中止。"
            "每批请求 2 MiB，单项回传 1 MiB。尾项 skipped_count 表示未执行数。"
            "tools.readAll({path})、tools.globAll、tools.listAll 返回 {value,truncated,next,error}，核对完整性后汇总。"
            "artifact(path,desc) 仅放入成果栏。需在正文引用图片或视频且工具可用时，用 return tools.show_artifacts({items}).text。"
            "tools.budget() 查余量。限 128 次调用、256 次查询、8 MiB 回传，输出默认 32 KiB，超限只给预览。"
            "首行可设 // timeout_ms: 90000, max_output_tokens: 12000。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "code": {
                    "type": "string",
                    "description": "JS 函数体",
                },
                "script": {
                    "type": "string",
                    "description": "本地 .js 脚本路径",
                },
                "args": {
                    "type": "object",
                    "description": "脚本内用 args 读取",
                },
                "description": {"type": "string", "description": "说明本次编排目的，明确写入、命令或外部操作"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 120, "description": "秒，默认 20"},
            },
            "required": ["description"],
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
    if op == "call" and name == "artifact":
        return {
            "ok": False,
            "code": "unavailable",
            "error": "artifact 是脚本内建函数，请用 artifact(path, description) 或 tools.artifact(...)",
            "data": None,
        }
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
        return {
            "ok": False,
            "code": code,
            "error": str(exc)[:500],
            "text": getattr(exc, "text", ""),
            "data": getattr(exc, "data", None),
        }


def _parallel_safe(entry):
    return getattr(entry, "ptc_parallel", False) is True


def _parallel(jobs, lookup, run, max_workers=_PARALLELISM):
    """并行安全检查按项返回，混入无效工具不会废弃整批结果。"""
    planned = []
    for job in jobs:
        name = job.get("name") if isinstance(job, dict) else None
        if not isinstance(name, str) or not name:
            planned.append((None, {}, {"ok": False, "code": "arguments", "error": "缺少工具名", "data": None}))
            continue
        entry = lookup(name) if lookup else None
        if not _parallel_safe(entry):
            planned.append(
                (
                    None,
                    {},
                    {
                        "ok": False,
                        "code": "parallel_not_allowed",
                        "error": f"工具不允许并行：{name}",
                        "data": None,
                    },
                )
            )
            continue
        planned.append((entry, job.get("args", {}), None))

    if not planned:
        return

    def execute(item):
        entry, args, error = item
        if error:
            return error
        current = lookup(entry.name)
        if current is None or current.registration is not entry.registration or not _parallel_safe(current):
            raise PermissionError("并行工具已变更")
        return run("call", entry.name, args)

    if len(planned) == 1:
        yield execute(planned[0])
        return
    workers = min(max_workers, len(planned))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ptc") as pool:
        yield from pool.map(execute, planned, buffersize=workers)


_UNKNOWN_NAME = re.compile(r"([A-Za-z_$][\w$]*) is not defined")
_NOT_FUNCTION = re.compile(r"not a function")
_UNDEFINED_ACCESS = re.compile(
    r"[Cc]annot read propert|undefined is not an object|null is not an object|of undefined|of null"
)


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
    """仅连续的安全只读调用可重叠，遇到写入或命令先等前面的读完成。"""
    pending = []
    for job in jobs:
        name = job.get("name") if isinstance(job, dict) else None
        entry = lookup(name) if lookup and isinstance(name, str) else None
        if _parallel_safe(entry):
            pending.append(job)
            continue
        if pending:
            yield from _parallel(pending, lookup, run)
            pending.clear()
        yield run("call", name, job.get("args", {}) if isinstance(job, dict) else {})
    if pending:
        yield from _parallel(pending, lookup, run)


def _serve(pipe, dispatch, cancelled, deadline, describe, lookup, output_limit, workdir, progress, executor):
    remaining = 8 * 1024 * 1024
    calls = queries = executed_calls = 0
    call_count_lock = Lock()
    bridge_request_bytes = 0
    bridge_response_bytes = 0
    rejected_result_bytes = 0
    result_budget_exhausted = False
    artifacts = []
    images = []
    todos = None
    base_dir = Path(workdir) if workdir else Path.cwd()

    def collect_artifact(item):
        """解析 artifact 路径（相对工作目录），校验为普通文件后收入成果栏。"""
        if not isinstance(item, dict):
            return
        raw = item.get("path")
        if not isinstance(raw, str) or not raw.strip():
            return
        try:
            path = Path(os.path.expandvars(raw.strip())).expanduser()
            if not path.is_absolute():
                path = base_dir / path
            if not path.is_file():
                return
            entry = dict(item)
            entry["path"] = str(path)
            if not entry.get("size"):
                size = path.stat().st_size
                if size:
                    entry["size"] = size
            artifacts.append(entry)
        except OSError:
            return

    def check():
        if cancelled():
            raise InterruptedError("程序已取消")
        if time.monotonic() >= deadline:
            raise TimeoutError("程序执行超时")

    def failure(code, message, **details):
        return {"ok": False, "code": code, "error": message, "text": "", "data": None, **details}

    def reserve_calls(count):
        nonlocal calls
        allowed = min(max(0, count), max(0, _MAX_CALLS - calls))
        calls += allowed
        progress["call_budget_used"] = calls
        return allowed

    def run(op, name, args):
        nonlocal executed_calls
        check()
        if op == "call":
            if result_budget_exhausted:
                return failure("result_budget_exceeded", "累计工具回传预算已用完，请输出已收集结果")
            with call_count_lock:
                executed_calls += 1
        return _request(op, name, args, dispatch, describe, deadline, lookup)

    def encode(reply, reserve_bytes=0):
        nonlocal remaining, todos, bridge_response_bytes, rejected_result_bytes, result_budget_exhausted
        check()
        value = reply.get("value")
        if isinstance(value, dict) and describe:
            artifacts.extend(value.get("artifacts") or [])
            if "todos" in value:
                todos = value["todos"]
        try:
            data = json.dumps(reply, ensure_ascii=False, allow_nan=False).encode()
        except (TypeError, ValueError) as exc:
            reply = failure("result_not_serializable", f"工具结果无法转为 JSON：{str(exc)[:240]}")
            data = json.dumps(reply, ensure_ascii=False).encode()

        replacement = None
        control_reply = reply.get("code") in {"call_limit", "result_budget_exceeded"}
        if not control_reply and len(data) > 1024 * 1024:
            rejected_result_bytes += len(data)
            replacement = failure(
                "result_too_large",
                "单项工具结果超过 1 MiB，请缩小读取范围或改用分页读取",
                original_bytes=len(data),
                limit_bytes=1024 * 1024,
            )
            # 仅返回原页行数。readAll 可据此缩页，单行超限时不重复读取。
            if isinstance(value, dict) and type(value.get("line_count")) is int:
                replacement["line_count"] = value["line_count"]
        elif not control_reply and len(data) > max(0, remaining - reserve_bytes):
            rejected_result_bytes += len(data)
            result_budget_exhausted = True
            replacement = failure(
                "result_budget_exceeded",
                "累计工具回传超过 8 MiB，请输出已收集结果",
                original_bytes=len(data),
                remaining_bytes=max(0, remaining - reserve_bytes),
            )
        if replacement is not None:
            data = json.dumps(replacement, ensure_ascii=False).encode()
        elif not control_reply:
            remaining -= len(data)

        bridge_response_bytes += len(data)
        progress["bridge_response_bytes"] = bridge_response_bytes
        progress["rejected_result_bytes"] = rejected_result_bytes
        progress["result_budget_exhausted"] = result_budget_exhausted
        return data

    def encode_batch(parts):
        nonlocal remaining, bridge_response_bytes
        data = b'{"ok":true,"value":[' + b",".join(parts) + b"]}"
        overhead = len(data) - sum(map(len, parts))
        remaining = max(0, remaining - overhead)
        bridge_response_bytes += overhead
        progress["bridge_response_bytes"] = bridge_response_bytes
        return data

    def call_limit_reply(skipped_count=None, start_index=None):
        details = {}
        if skipped_count is not None:
            details["skipped_count"] = skipped_count
        if start_index is not None:
            details["start_index"] = start_index
        return failure(
            "call_limit",
            f"本次脚本已达到 {_MAX_CALLS} 次工具调用上限，已返回已完成结果",
            **details,
        )

    def result_limit_reply(skipped_count=None, start_index=None):
        details = {}
        if skipped_count is not None:
            details["skipped_count"] = skipped_count
        if start_index is not None:
            details["start_index"] = start_index
        return failure("result_budget_exceeded", "累计工具回传预算已用完，请输出已收集结果", **details)

    deferred = {}
    batch_ids = count()

    def drain_deferred():
        """同步请求前等在飞的 defer 批次完成，保持批次完成后脚本才继续的顺序。"""
        futures = [info["future"] for info in deferred.values() if info.get("future") is not None]
        for future in futures:
            while not future.done():
                check()
                wait([future], timeout=0.02)
            future.result()

    def run_deferred(batch_id, jobs, allowed, envelope_bytes):
        parts = []
        runner = _run_batch(jobs[:allowed], lookup, run)
        try:
            for index, item in enumerate(runner):
                parts.append(encode(item, envelope_bytes))
                if result_budget_exhausted:
                    runner.close()
                    skipped = len(jobs) - index - 1
                    if skipped:
                        parts.append(encode(result_limit_reply(skipped, index + 1), envelope_bytes))
                    break
            else:
                if not result_budget_exhausted and allowed < len(jobs):
                    parts.append(encode(call_limit_reply(len(jobs) - allowed, allowed), envelope_bytes))
        finally:
            runner.close()
        deferred[batch_id]["data"] = encode_batch(parts)

    while True:
        check()
        if not pipe.poll(0.05):
            continue
        frame = pipe.recv_bytes(2 * 1024 * 1024 + 1)
        payload = frame[1:].decode()
        if frame.startswith(b"?"):
            bridge_request_bytes += len(frame) - 1
            progress["bridge_request_bytes"] = bridge_request_bytes
        if frame.startswith(b"~"):
            snapshot = json.loads(payload)
            progress["emits"] += 1
            progress["last_emit"] = snapshot
            progress["last_emit_original_bytes"] = snapshot.get("original_bytes", 0)
            progress["last_emit_truncated"] = snapshot.get("truncated", False)
            continue
        if frame.startswith(b"!"):
            raise ValueError(_with_hint(payload, lookup))
        if frame.startswith(b"#"):
            images.append(json.loads(payload))
            continue
        if frame.startswith(b"@"):
            try:
                collect_artifact(json.loads(payload))
            except ValueError:
                pass
            continue
        if frame.startswith(b"="):
            if len(frame) > output_limit + 256:
                raise ValueError(f"输出超过 {(output_limit + 1023) // 1024} KiB")
            json.loads(payload)
            stats = {
                "calls": executed_calls,
                "call_budget_used": calls,
                "queries": queries,
                "emits": progress["emits"],
                "bridge_request_bytes": bridge_request_bytes,
                "bridge_response_bytes": bridge_response_bytes,
                "rejected_result_bytes": rejected_result_bytes,
                "result_budget_exhausted": result_budget_exhausted,
                "final_output_bytes": len(frame) - 1,
                "estimated_bytes_reduced": max(0, bridge_response_bytes - (len(frame) - 1)),
            }
            return ToolResult(
                True,
                content=payload,
                data=stats,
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
        if op not in ("defer", "poll"):
            drain_deferred()
        if op == "budget":
            data = encode(
                {
                    "ok": True,
                    "value": {
                        "calls": calls,
                        "queries": queries,
                        "remaining_calls": max(0, _MAX_CALLS - calls),
                        "remaining_queries": max(0, _MAX_QUERIES - queries),
                        "remaining_result_bytes": max(0, remaining),
                        "remaining_ms": max(0, int((deadline - time.monotonic()) * 1000)),
                    },
                }
            )
        elif op in ("names", "schema", "search"):
            if queries >= _MAX_QUERIES:
                data = encode(failure("query_limit", f"本次脚本已达到 {_MAX_QUERIES} 次工具目录查询上限"))
            elif result_budget_exhausted:
                data = encode(result_limit_reply())
            else:
                queries += 1
                progress["queries"] = queries
                data = encode(run(op, name, args))
        elif op == "batch":
            rows = args.get("jobs") if isinstance(args, dict) else None
            requested = args.get("concurrency") if isinstance(args, dict) else None
            settle = args.get("settle", True) if isinstance(args, dict) else True
            if not isinstance(name, str) or not name or not isinstance(rows, list) or not rows:
                raise ValueError("tools.batch 需要工具名和非空参数数组")
            if requested is not None and (type(requested) is not int or not 1 <= requested <= _PARALLELISM):
                raise ValueError(f"并行度须为 1–{_PARALLELISM}")
            if type(settle) is not bool:
                raise ValueError("settle 须为布尔值")
            entry = lookup(name) if lookup else None
            safe_parallel = _parallel_safe(entry)
            concurrency = requested or (_PARALLELISM if safe_parallel else 1)
            concurrency = min(concurrency, len(rows))
            parts = []
            remaining_calls = max(0, _MAX_CALLS - calls)
            max_return_rows = min(len(rows), remaining_calls) + int(len(rows) > remaining_calls)
            envelope_bytes = len(b'{"ok":true,"value":[]}') + max_return_rows - 1
            offset = 0

            # 一批复用一组线程，每波结束后核对预算和失败状态，不预派发下一波。
            # 按批绑定目标，避免热重载后剩余参数被交给同名的新实现。
            def execute_row(row):
                current = lookup(name) if lookup else None
                if getattr(current, "registration", None) is not getattr(entry, "registration", None):
                    raise PermissionError("批量工具已变更")
                if requested is None and concurrency > 1 and not _parallel_safe(current):
                    raise PermissionError("批量工具的并行权限已变更")
                call_args = row.get("args", {}) if isinstance(row, dict) else row
                return run("call", name, call_args)

            workers = ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="ptc") if concurrency > 1 else None
            with workers or nullcontext() as pool:
                while offset < len(rows):
                    if result_budget_exhausted:
                        parts.append(encode(result_limit_reply(len(rows) - offset, offset), envelope_bytes))
                        break
                    wanted = min(concurrency, len(rows) - offset)
                    allowed = reserve_calls(wanted)
                    if allowed == 0:
                        parts.append(encode(call_limit_reply(len(rows) - offset, offset), envelope_bytes))
                        break
                    chunk = rows[offset : offset + allowed]
                    current = list(pool.map(execute_row, chunk)) if pool else [execute_row(chunk[0])]
                    failed_chunk = False
                    for item in current:
                        encoded_item = encode(item, envelope_bytes)
                        parts.append(encoded_item)
                        # 编码阶段也可能因预算或序列化失败改写状态。默认逐项返回时无需再解码。
                        if not settle and not json.loads(encoded_item).get("ok"):
                            failed_chunk = True
                    offset += allowed
                    if failed_chunk:
                        break
                    if result_budget_exhausted and offset < len(rows):
                        parts.append(encode(result_limit_reply(len(rows) - offset, offset), envelope_bytes))
                        break
                    if allowed < wanted:
                        parts.append(encode(call_limit_reply(len(rows) - offset, offset), envelope_bytes))
                        break
            data = encode_batch(parts)
        elif op == "defer":
            jobs = args.get("jobs") if isinstance(args, dict) else None
            if not isinstance(jobs, list) or not jobs:
                raise ValueError("并行需要非空调用数组")
            batch_id = next(batch_ids)
            info = {"future": None, "data": None}
            deferred[batch_id] = info
            remaining_calls = max(0, _MAX_CALLS - calls)
            max_return_rows = (
                1 if result_budget_exhausted else (min(len(jobs), remaining_calls) + int(len(jobs) > remaining_calls))
            )
            envelope_bytes = len(b'{"ok":true,"value":[]}') + max_return_rows - 1
            if result_budget_exhausted:
                info["data"] = encode_batch([encode(result_limit_reply(len(jobs), 0), envelope_bytes)])
            else:
                allowed = reserve_calls(len(jobs))
                if allowed == 0:
                    info["data"] = encode_batch([encode(call_limit_reply(len(jobs), 0), envelope_bytes)])
                else:
                    info["future"] = executor.submit(run_deferred, batch_id, jobs, allowed, envelope_bytes)
            data = json.dumps({"ok": True, "value": {"batch": batch_id}}, ensure_ascii=False).encode()
        elif op == "poll":
            batch_id = args.get("batch") if isinstance(args, dict) else None
            info = deferred.get(batch_id)
            if info is None:
                data = encode(failure("tool_error", f"未知的批次：{batch_id}"))
            else:
                future = info["future"]
                # 单批且无 JS 定时器时直接等完成通知，减少一次固定 10 ms 休眠。
                if future is not None and not future.done() and args.get("wait") is True:
                    wait([future], timeout=min(0.01, max(0, deadline - time.monotonic())))
                    check()
                if future is not None and not future.done():
                    data = b'{"ok":true,"value":false}'
                else:
                    if future is not None:
                        future.result()
                    data = info["data"]
                    del deferred[batch_id]
        elif op in ("call", "parallel"):
            jobs = args.get("jobs") if op == "parallel" and isinstance(args, dict) else None
            if op == "parallel" and (not isinstance(jobs, list) or not jobs):
                raise ValueError("并行需要非空调用数组")
            if jobs:
                remaining_calls = max(0, _MAX_CALLS - calls)
                max_return_rows = (
                    1
                    if result_budget_exhausted
                    else (min(len(jobs), remaining_calls) + int(len(jobs) > remaining_calls))
                )
                envelope_bytes = 2 + max_return_rows - 1
                if result_budget_exhausted:
                    parts = [encode(result_limit_reply(len(jobs), 0), envelope_bytes)]
                else:
                    allowed = reserve_calls(len(jobs))
                    active = jobs[:allowed]
                    runner = _parallel(active, lookup, run)
                    parts = []
                    for index, item in enumerate(runner):
                        parts.append(encode(item, envelope_bytes))
                        if result_budget_exhausted:
                            runner.close()
                            skipped = len(jobs) - index - 1
                            if skipped:
                                parts.append(encode(result_limit_reply(skipped, index + 1), envelope_bytes))
                            break
                    if not result_budget_exhausted and allowed < len(jobs):
                        parts.append(encode(call_limit_reply(len(jobs) - allowed, allowed), envelope_bytes))
                data = b"[" + b",".join(parts) + b"]"
                overhead = len(data) - sum(map(len, parts))
                remaining = max(0, remaining - overhead)
                bridge_response_bytes += overhead
                progress["bridge_response_bytes"] = bridge_response_bytes
            elif op == "call":
                if result_budget_exhausted:
                    data = encode(result_limit_reply())
                elif reserve_calls(1):
                    data = encode(run("call", name, args))
                else:
                    data = encode(call_limit_reply())
            else:
                raise ValueError("并行需要非空调用数组")
        else:
            raise ValueError("无效的接口")
        pipe.send_bytes(data)


def _script_budget(code):
    """脚本开头注释可覆盖预算：// timeout_ms: 90000, max_output_tokens: 12000。

    同一行用逗号/分号/空格分隔多个键值也生效。
    """
    budget = {}
    for line in code.splitlines()[:3]:
        stripped = line.strip()
        if not stripped.startswith("//"):
            continue
        for key, value in _BUDGET_LINE.findall(stripped[2:]):
            budget[key] = int(value)
    return budget


def _trace_summary(dispatch, started, progress=None):
    bridge = getattr(dispatch, "__self__", None)
    lock = getattr(bridge, "_trace_lock", None)
    if lock:
        with lock:
            children = list(getattr(bridge, "trace", []))
            max_parallel = getattr(bridge, "max_parallel", 0)
    else:
        children = list(getattr(bridge, "trace", []))
        max_parallel = getattr(bridge, "max_parallel", 0)
    totals = {}
    for item in children:
        row = totals.setdefault(item["name"], {"calls": 0, "failures": 0, "elapsed_ms": 0.0})
        row["calls"] += 1
        row["failures"] += not item["success"]
        row["elapsed_ms"] = round(row["elapsed_ms"] + item["elapsed_ms"], 1)
    summary = {
        "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
        "child_calls": len(children),
        "child_failures": sum(not item["success"] for item in children),
        "child_tools": totals,
        "max_parallel": max_parallel,
    }
    if progress:
        summary.update(
            {
                key: progress[key]
                for key in (
                    "launcher",
                    "launch_ms",
                    "bridge_request_bytes",
                    "bridge_response_bytes",
                    "call_budget_used",
                    "queries",
                    "rejected_result_bytes",
                    "result_budget_exhausted",
                    "emits",
                    "last_emit_original_bytes",
                    "last_emit_truncated",
                )
                if key in progress
            }
        )
    return summary


def _partial_emit_note(progress):
    snapshot = progress.get("last_emit")
    if not isinstance(snapshot, dict):
        return ""
    serialized = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))
    limit_kib = snapshot.get("limit_bytes", 8 * 1024) / 1024
    return f"\n失败前最后一次 emit 快照（预算 {limit_kib:g} KiB）：{serialized}"


# 只复用未接触脚本的启动进程。每次执行都有独立的管道、进程和 QuickJS 上下文。
# 不在运行 Qt 的宿主中 fork，也不改 multiprocessing 的全局启动方式。
_LAUNCHER_IDLE = 60
# macOS 连续 fork 实测启动器 RSS 每次约增加 16 KiB。即使持续繁忙也要定期回收。
_LAUNCHER_MAX_RUNS = 128
_launcher_lock = Lock()
_launcher = None
_retry_after = 0.0


def _can_preload():
    import socket
    import sys

    return (
        os.name == "posix"
        and hasattr(os, "fork")
        and hasattr(socket, "send_fds")
        and not getattr(sys, "frozen", False)
        and bool(sys.executable)
        and time.monotonic() >= _retry_after
    )


def _close_launcher():
    """调用方持有 _launcher_lock。关闭控制管道也会通知启动进程回收其当前子进程。"""
    from subprocess import TimeoutExpired

    global _launcher
    if _launcher is None:
        return
    proc, control, _, _ = _launcher
    _launcher = None
    control.close()
    try:
        proc.wait(timeout=0.5)
    except TimeoutExpired:
        proc.kill()
        proc.wait()


def _reap_launcher(proc, control):
    proc.wait()
    control.close()


def _start_isolated(child):
    import socket
    import subprocess
    import sys
    from threading import Thread

    global _launcher
    stat = os.stat(_RUNTIME)
    version = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
    if _launcher:
        proc, _, previous, runs = _launcher
        if previous != version or runs >= _LAUNCHER_MAX_RUNS or proc.poll() is not None:
            _close_launcher()
    warm = _launcher is not None
    if not warm:
        control, remote = socket.socketpair()
        control.settimeout(1.0)
        try:
            # 只传控制端，代码、参数和会话数据均不进入命令行或启动进程。
            proc = subprocess.Popen(
                [sys.executable, "-I", "-S", _RUNTIME, str(remote.fileno()), str(_LAUNCHER_IDLE)],
                pass_fds=(remote.fileno(),),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except BaseException:
            control.close()
            raise
        finally:
            remote.close()
        _launcher = proc, control, version, 0
        # 空闲退出后立即回收，不等下一次调用或应用退出。
        Thread(target=_reap_launcher, args=(proc, control), daemon=True, name="ptc-launcher-reap").start()
    proc, control, _, runs = _launcher
    socket.send_fds(control, [b"+"], [child.fileno()])
    if control.recv(1) != b"+":
        raise OSError("PTC 启动器未就绪")
    _launcher = proc, control, version, runs + 1
    return "warm" if warm else "cold"


@contextmanager
def _script_pipe(code, output_limit, timeout, args, progress):
    global _retry_after
    ctx = multiprocessing.get_context("spawn")
    if _can_preload() and _launcher_lock.acquire(blocking=False):
        try:
            payload = json.dumps([code, output_limit, timeout, args], ensure_ascii=False).encode()
            if len(payload) <= 2 * 1024 * 1024:
                parent, child = ctx.Pipe()
                with parent, child:
                    try:
                        progress["launcher"] = _start_isolated(child)
                    except (EOFError, OSError, ImportError, RuntimeError):
                        # 仅在脚本交付前允许回退，交付后绝不重试有副作用的脚本。
                        _close_launcher()
                        # 例如依赖只能经 .pth 加载，避免每个脚本都支付一次失败启动。
                        _retry_after = time.monotonic() + _LAUNCHER_IDLE
                    else:
                        child.close()
                        try:
                            parent.send_bytes(payload)
                            yield parent
                        finally:
                            _finish_isolated()
                        return
        finally:
            _launcher_lock.release()

    parent, child = ctx.Pipe()
    with parent, child:
        # 打包、Windows、启动器忙或不可用时保留原始独立 spawn 路径。
        progress["launcher"] = "spawn"
        proc = ctx.Process(
            target=runpy.run_path,
            args=(
                _RUNTIME,
                {"pipe": child, "program": code, "output_limit": output_limit, "timeout": timeout, "args": args},
                "__ptc__",
            ),
            daemon=True,
        )
        try:
            proc.start()
            child.close()
            yield parent
        finally:
            parent.close()
            if proc.pid is not None:
                proc.join(0.1)
                if proc.is_alive():
                    proc.kill()
                    proc.join()
            proc.close()


def _finish_isolated():
    _, control, _, _ = _launcher
    try:
        control.sendall(b"-")
        if control.recv(1) == b"-":
            return
    except (OSError, EOFError):
        pass
    _close_launcher()


def _impl(tool_ctx, code=None, description="", timeout=20, script=None, args=None):
    has_code = isinstance(code, str) and bool(code.strip())
    has_script = isinstance(script, str) and bool(script.strip())
    if has_code == has_script:
        return ToolResult(False, error="请用 code 提供 JS 程序，或用 script 指定已保存脚本文件（二选一）")
    if args is None:
        args = {}
    elif not isinstance(args, dict):
        return ToolResult(False, error="args 须为对象")
    if type(timeout) is not int or not 1 <= timeout <= 120:
        return ToolResult(False, error="timeout 必须为 1–120 秒的整数")
    if has_script and isinstance(script, str):
        path = Path(script).expanduser()
        if not path.is_absolute():
            workdir = tool_ctx.get("workdir")
            path = Path(workdir) / path if workdir else path
        try:
            # 先按字节限读，避免超大脚本在预算检查前被完整加载。
            with path.open("rb") as stream:
                raw = stream.read(131072 + 1)
            if len(raw) > 131072:
                return ToolResult(False, error="请提供不超过 128 KiB 的程序")
            code = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        except OSError as exc:
            return ToolResult(False, error=f"读取脚本失败：{exc}")
        except UnicodeDecodeError:
            return ToolResult(False, error=f"脚本不是 UTF-8 文本：{path}")
    if not isinstance(code, str) or not code.strip() or len(code.encode()) > 131072:
        return ToolResult(False, error="请提供不超过 128 KiB 的程序")
    budget = _script_budget(code)
    if 1000 <= budget.get("timeout_ms", 0) <= 120000:
        timeout = max(1, min(120, (budget["timeout_ms"] + 999) // 1000))
    output_limit = _DEFAULT_OUTPUT
    if 1 <= budget.get("max_output_tokens", 0) <= 20000:
        output_limit = min(_MAX_OUTPUT, max(1024, budget["max_output_tokens"] * 4))
    dispatch = tool_ctx.get("dispatch_tool") or tool_ctx.get("dispatch_readonly")
    if not dispatch:
        return ToolResult(False, error="当前执行环境未接入主会话审批，不能执行本地 PTC")
    pool = tool_ctx.get("capabilities")
    api = pool["tool.read"]() if pool is not None and "tool.read" in pool else None
    lookup = api["dispatch_info"] if api else None
    progress = {"emits": 0, "last_emit": None, "call_budget_used": 0, "queries": 0}
    started = time.monotonic()
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ptc-defer")
    try:
        if tool_ctx["is_cancelled"]():
            raise InterruptedError("程序已取消")
        with _script_pipe(code, output_limit, timeout, args, progress) as parent:
            progress["launch_ms"] = round((time.monotonic() - started) * 1000, 2)
            result = _serve(
                parent,
                dispatch,
                tool_ctx["is_cancelled"],
                time.monotonic() + timeout,
                tool_ctx.get("describe_tools"),
                lookup,
                output_limit,
                tool_ctx.get("workdir"),
                progress,
                executor,
            )
        result.data.update(_trace_summary(dispatch, started, progress))
        return result
    except EOFError:
        note = _partial_emit_note(progress)
        return ToolResult(
            False,
            error=f"本地 PTC 进程异常退出{note}",
            data=_trace_summary(dispatch, started, progress),
        )
    except Exception as exc:
        message = str(exc)[:1600]
        note = _partial_emit_note(progress)
        return ToolResult(False, error=f"本地 PTC：{message}{note}", data=_trace_summary(dispatch, started, progress))
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def register(pool):
    pool["tool.provider.register"](
        "programmatic",
        _SCHEMA,
        impl=_impl,
        danger="safe",
        icon="programmatic",
        cn_name="脚本调用",
        group="工具编排",
        description="按当前会话权限编排工具，每步分别检查权限",
        preview=lambda args: args.get("description", ""),
        metadata={
            "discovery_intent": "orchestrate",
            "nested_tools": _LEGACY,
            "nested_mode": "session",
            "legacy_services": (),
            "normalize_nested_args": _normalize,
            "nested_forwarder": "tool_execute",
            "ordered_calls": True,
        },
    )
