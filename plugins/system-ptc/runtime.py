"""每次执行启动一个独立进程；只通过有长度上限的 JSON 字节帧与父进程通信。"""

import json
import re

_PREFIX_LINES = 2
_BOOT_FILE = "ptc-boot.js"
_USER_FILE = "ptc-user.js"
_FRAME_LINE = re.compile(r"^\s*at\s+(?:(?P<fn>.*?)\s+\()?(?P<file>[^\s:()]+):(?P<line>\d+):(?P<col>\d+)")
_PREFIX = "'use strict'; var __result, __error, __stack; (async () => {\ntry { __result = await (async () => {\n"
_SUFFIX = "\n})(); }\ncatch (e) { __error = String(e); __stack = e && e.stack ? String(e.stack) : ''; }\n})();"

_BOOT = """
'use strict';
const request = (op, name, args) => JSON.parse(__call(JSON.stringify([op, name, args])));
function unwrap(reply) {
    if (!reply.ok) throw Object.assign(new Error(reply.error), outcome(reply));
    return reply.value;
}
function outcome(reply) {
    if (!reply.ok) return {text:'', data:null, ...reply};
    const value = reply.value;
    return {text:'', ...value, ok:true, error:null, data:value.data ?? value};
}
let collecting = false;
function invoke(name, args = {}, strict = false) {
    if (collecting) return {name, args};
    const reply = request('call', name, args);
    return strict ? unwrap(reply) : outcome(reply);
}
function parallel(jobs) {
    if (collecting || !Array.isArray(jobs)) throw new Error('并行需要非嵌套调用数组');
    if (!jobs.length) return [];
    let rows;
    collecting = true;
    try { rows = jobs.map(job => typeof job === 'function' ? job() : job); }
    finally { collecting = false; }
    const reply = request('parallel', null, {jobs:rows});
    if (!Array.isArray(reply)) {
        throw Object.assign(new Error((reply && reply.error) || '并行调用失败'), {code: reply && reply.code});
    }
    return reply.map(outcome);
}
function readAll(options = {}) {
    const {path, maxLines = 2000, startline = 1} = options;
    if (typeof path !== 'string' || !path) throw new Error('readAll 需要 path');
    if (!Number.isInteger(maxLines) || maxLines < 1) throw new Error('readAll 的 maxLines 必须是正整数');
    if (!Number.isInteger(startline) || startline < 1) throw new Error('readAll 的 startline 必须是正整数');
    const parts = [];
    let cursor = startline, saved = 0, next = null;
    while (saved < maxLines) {
        const want = Math.min(500, maxLines - saved);
        const args = {path, startline: cursor, endline: cursor + want - 1};
        if (options.show_line_numbers) args.show_line_numbers = true;
        const page = tools.read(args);
        const body = page.text ?? '';
        const got = body === '' ? 0 : body.split('\\n').length;
        if (body) parts.push(body);
        saved += got;
        next = page.next_startline ?? null;
        if (next === null || got === 0 || next <= cursor) break;
        cursor = next;
    }
    return {text: parts.join('\\n'), lines: saved, truncated: next !== null, next_startline: next};
}
function globAll(options = {}) {
    const {total = 500, limit = 500, ...rest} = options;
    if (!rest.pattern) throw new Error('globAll 需要 pattern');
    if (!Number.isInteger(total) || total < 1) throw new Error('globAll 的 total 必须是正整数');
    const perPage = Number.isInteger(limit) && limit > 0 ? Math.min(500, limit) : 500;
    const items = [];
    let offset = rest.offset ?? 0, next = null;
    while (items.length < total) {
        const page = tools.glob({...rest, offset, limit: Math.min(perPage, total - items.length)});
        items.push(...(page.items || []));
        next = page.next_offset ?? null;
        if (next === null || next <= offset || items.length >= total) break;
        offset = next;
    }
    return {items, truncated: next !== null, next_offset: next};
}
function listAll(options = {}) {
    const {total = 500, limit = 500, ...rest} = options;
    if (!Number.isInteger(total) || total < 1) throw new Error('listAll 的 total 必须是正整数');
    const perPage = Number.isInteger(limit) && limit > 0 ? Math.min(500, limit) : 500;
    const items = [];
    let offset = rest.offset ?? 0, next = null;
    while (items.length < total) {
        const page = tools.list({...rest, offset, limit: Math.min(perPage, total - items.length)});
        items.push(...(page.items || []));
        next = page.next_offset ?? null;
        if (next === null || next <= offset || items.length >= total) break;
        offset = next;
    }
    return {items, truncated: next !== null, next_offset: next};
}
function budget() {
    const info = unwrap(request('budget', null, {}));
    info.pending_calls = __pending.size;
    info.remaining_calls = Math.max(0, info.remaining_calls - info.pending_calls);
    return info;
}
// sleep：登记唤醒时间，脚本让出控制权后由宿主按时等待再 resolve（计入超时/取消）。
const __sleepers = new Set();
function sleep(ms) {
    if (typeof ms !== 'number' || !Number.isFinite(ms) || ms < 0) throw new Error('sleep 需要非负毫秒数');
    return new Promise(resolve => { __sleepers.add({at: Date.now() + ms, resolve}); });
}
function __next_sleep() {
    let best = -1;
    for (const item of __sleepers) {
        const left = Math.max(0, item.at - Date.now());
        if (best < 0 || left < best) best = left;
    }
    return best;
}
function __wake_sleepers() {
    const now = Date.now();
    for (const item of [...__sleepers]) {
        if (item.at <= now) { __sleepers.delete(item); item.resolve(); }
    }
}
// 真并发：defer 只登记不执行，脚本让出控制权后由宿主批量执行再 resolve。
const __pending = new Map();
let __seq = 0;
function defer(name, args = {}) {
    if (typeof name !== 'string' || !name) throw new Error('defer 需要工具名');
    const id = ++__seq;
    return new Promise((resolve, reject) => {
        __pending.set(id, {name, args, resolve, reject});
    });
}
function __settle(id, reply) {
    const item = __pending.get(id);
    if (!item) return;
    __pending.delete(id);
    if (reply.ok) item.resolve(outcome(reply));
    else item.reject(Object.assign(new Error(reply.error), outcome(reply)));
}
function __flush() {
    const jobs = [];
    for (const [id, item] of __pending) jobs.push({id, name: item.name, args: item.args});
    if (!jobs.length) return false;
    const replies = request('defer', null, {jobs});
    jobs.forEach(({id}, i) => __settle(id, Array.isArray(replies) ? replies[i] : replies));
    return true;
}
const tools = new Proxy(Object.create(null), {
    get(_, key) {
        if (key === 'call') return (name,args) => invoke(name,args);
        if (key === 'require') return (name,args) => invoke(name,args,true);
        if (key === 'parallel') return parallel;
        if (key === 'defer') return defer;
        if (key === 'names') return () => unwrap(request('names', null, {}));
        if (key === 'schema') return name => unwrap(request('schema', name, {}));
        if (key === 'search') return query => unwrap(request('search', query, {}));
        if (key === 'readAll') return readAll;
        if (key === 'globAll') return globAll;
        if (key === 'listAll') return listAll;
        if (key === 'budget') return budget;
        if (key === 'artifact') return artifact;
        if (typeof key !== 'string' || key === 'then') return undefined;
        return args => invoke(key, args, true);
    }
});
function searchTools(query) { return unwrap(request('search', query, {})); }
function describeTool(name) { return unwrap(request('schema', name, {})); }
function toolText(result) {
    if (!result) return '';
    if (typeof result.text === 'string') return result.text;
    if (typeof result.content === 'string') return result.content;
    if (Array.isArray(result.content)) {
        return result.content
            .filter(block => block && block.type === 'text' && typeof block.text === 'string')
            .map(block => block.text)
            .join('\\n');
    }
    return '';
}
function toolJson(result) {
    if (result && result.data !== undefined && result.data !== null) return result.data;
    const text = toolText(result);
    try { return JSON.parse(text); } catch (e) { return null; }
}
let emitted = false, output;
function emit(value) {
    emitted = true;
    output = value;
    // 硬超时可能直接结束子进程，提前把有限的进度摘要交给父进程。
    let preview;
    try { preview = JSON.stringify(value); } catch (_) {}
    __progress((preview ?? '').slice(0, 501).replace(/[\\uD800-\\uDBFF]$/, ''));
}
function text(value) { emit(String(value)); }
function image(block) {
    if (!block) throw new Error('image 需要图片块或 data URI');
    const error = __image(JSON.stringify(block));
    if (error) throw new Error(error);
}
// 成果：把已存在的文件加入本次调用的成果栏；可在脚本中多次调用。
// 直接发 @ 帧，由宿主解析相对路径、校验文件并汇入成果栏。
function artifact(path, description = '') {
    if (path && typeof path === 'object') {
        description = path;
        path = path.path;
    }
    if (typeof path !== 'string' || !path) throw new Error('artifact 需要文件路径');
    const item = typeof description === 'string' ? {path, description} : {...(description || {}), path};
    const error = __artifact(JSON.stringify(item));
    if (error) throw new Error(error);
}
// 标准库补齐：QuickJS 默认不带文本编解码与结构化深拷贝。
class TextEncoder {
    encode(input = '') {
        const text = String(input);
        const bytes = [];
        for (let i = 0; i < text.length; i++) {
            let code = text.charCodeAt(i);
            if (code >= 0xD800 && code <= 0xDBFF && i + 1 < text.length) {
                const low = text.charCodeAt(i + 1);
                if (low >= 0xDC00 && low <= 0xDFFF) {
                    code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00);
                    i++;
                }
            }
            if (code < 0x80) bytes.push(code);
            else if (code < 0x800) bytes.push(0xC0 | (code >> 6), 0x80 | (code & 0x3F));
            else if (code < 0x10000) bytes.push(0xE0 | (code >> 12), 0x80 | ((code >> 6) & 0x3F), 0x80 | (code & 0x3F));
            else bytes.push(0xF0 | (code >> 18), 0x80 | ((code >> 12) & 0x3F), 0x80 | ((code >> 6) & 0x3F), 0x80 | (code & 0x3F));
        }
        return new Uint8Array(bytes);
    }
}
class TextDecoder {
    decode(input = new Uint8Array(0)) {
        const bytes = input instanceof Uint8Array ? input : new Uint8Array(input);
        let out = '';
        let i = 0;
        while (i < bytes.length) {
            const a = bytes[i++];
            let code;
            if (a < 0x80) code = a;
            else if (a < 0xE0) {
                code = ((a & 0x1F) << 6) | (bytes[i++] & 0x3F);
            } else if (a < 0xF0) {
                code = ((a & 0x0F) << 12) | ((bytes[i++] & 0x3F) << 6) | (bytes[i++] & 0x3F);
            } else {
                code = ((a & 0x07) << 18) | ((bytes[i++] & 0x3F) << 12) | ((bytes[i++] & 0x3F) << 6) | (bytes[i++] & 0x3F);
            }
            if (code < 0x10000) out += String.fromCharCode(code);
            else {
                code -= 0x10000;
                out += String.fromCharCode(0xD800 + (code >> 10), 0xDC00 + (code & 0x3FF));
            }
        }
        return out;
    }
}
function structuredClone(value) {
    if (value === null || typeof value !== 'object') return value;
    if (value instanceof Date) return new Date(value.getTime());
    if (value instanceof RegExp) return new RegExp(value.source, value.flags);
    if (value instanceof Uint8Array) return new Uint8Array(value);
    if (value instanceof ArrayBuffer) return value.slice(0);
    if (Array.isArray(value)) return value.map(structuredClone);
    if (value instanceof Map) return new Map([...value].map(([k, v]) => [structuredClone(k), structuredClone(v)]));
    if (value instanceof Set) return new Set([...value].map(structuredClone));
    const out = {};
    for (const key of Object.keys(value)) out[key] = structuredClone(value[key]);
    return out;
}
"""


def _describe_error(message, stack, program):
    """把 QuickJS 的行号换算回用户脚本，并附上出错行源码与调用帧。

    只有 ptc-user.js 的帧属于用户脚本：ptc-boot.js 是运行时内部代码，
    不算调用链；内部帧存在时，用户栈顶文件仍给出真实行号。
    """
    lines = (program or "").split("\n")
    frames = []
    for row in (stack or "").splitlines():
        match = _FRAME_LINE.match(row)
        if not match or match.group("file") != _USER_FILE:
            continue
        line_no = int(match.group("line")) - _PREFIX_LINES
        if not 1 <= line_no <= len(lines) or not lines[line_no - 1].strip():
            continue
        frames.append((match.group("fn") or "", line_no))
    first = next((row.strip() for row in (message or "").splitlines() if row.strip()), "脚本错误")
    if not frames:
        return first
    line_no = frames[0][1]
    source = lines[line_no - 1].strip()
    if not source:
        return f"{first}（第 {line_no} 行）"
    detail = [first, f"  第 {line_no} 行: {source[:240]}"]
    chain = [f"{fn} 第 {n} 行" if fn and fn not in ("<eval>", "<anonymous>") else f"第 {n} 行" for fn, n in frames[:6]]
    if len(chain) > 1:
        detail.append("  调用帧: " + " ← ".join(chain))
    return "\n".join(detail)


def _bounded_output(result, limit):
    """预览是 JSON 字符串字段，转义和 UTF-8 字节都计入总预算。"""
    encoded = result.encode()
    if len(encoded) <= limit:
        return encoded
    info = {
        "truncated": True,
        "original_bytes": len(encoded),
        "limit_bytes": limit,
        "message": f"输出截断，超过 {limit / 1024:g} KiB，请缩小范围或先聚合",
        "preview": "",
    }
    available = limit - len(json.dumps(info, ensure_ascii=False).encode())
    head = encoded[:available].decode("utf-8", "ignore")
    # 仅计算 JSON 字符串内部的额外转义成本，避免在多字节字符中间切断。
    lo, hi = 0, len(head)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(json.dumps(head[:mid], ensure_ascii=False).encode()) - 2 <= available:
            lo = mid
        else:
            hi = mid - 1
    info["preview"] = head[:lo]
    return json.dumps(info, ensure_ascii=False).encode()


def run(pipe, program, output_limit=32768, timeout=None, args=None):
    try:
        import time

        import quickjs

        deadline = time.monotonic() + (float(timeout) if timeout is not None else 110.0)

        def call(frame):
            payload = frame.encode() if isinstance(frame, str) else b""
            if not payload or len(payload) > 2 * 1024 * 1024:
                return json.dumps(
                    {
                        "ok": False,
                        "code": "request_too_large",
                        "error": f"子调用请求为 {len(payload)} 字节，须为非空 JSON 且不超过 2 MiB，请拆分参数或批次",
                    },
                    ensure_ascii=False,
                )
            pipe.send_bytes(b"?" + payload)
            return pipe.recv_bytes(9 * 1024 * 1024).decode()

        def image(frame):
            if not isinstance(frame, str) or len(frame.encode()) > 2 * 1024 * 1024:
                return "图片超过 2 MiB"
            pipe.send_bytes(b"#" + frame.encode())
            return None

        def artifact_frame(frame):
            if not isinstance(frame, str) or len(frame.encode()) > 16384:
                return "artifact 参数超过 16 KiB"
            pipe.send_bytes(b"@" + frame.encode())
            return None

        def progress(frame):
            if isinstance(frame, str):
                pipe.send_bytes(b"~" + frame[:501].encode("utf-8", "replace"))

        vm = quickjs.Context()
        vm.set_memory_limit(64 * 1024 * 1024)
        vm.set_max_stack_size(256 * 1024)
        vm.add_callable("__call", call)
        vm.add_callable("__image", image)
        vm.add_callable("__artifact", artifact_frame)
        vm.add_callable("__progress", progress)
        vm.eval_bytecode(vm.compile(_BOOT, _BOOT_FILE))
        if args is not None:
            vm.eval("globalThis.args = " + json.dumps(args, ensure_ascii=False))

        def evaluate(source):
            try:
                return vm.eval_bytecode(vm.compile(source, _USER_FILE))
            except Exception as exc:
                if exc.__class__.__name__ == "JSException":
                    raise ValueError(_describe_error(str(exc), str(exc), program)) from exc
                raise

        evaluate(_PREFIX + program + _SUFFIX)
        # 驱动 Promise 队列：每次让出控制权后执行已登记的 defer 与 sleep，直到无事可做。
        while True:
            while vm.execute_pending_job():
                pass
            error = vm.eval("__error")
            if error:
                stack = vm.eval("__stack") or ""
                raise ValueError(_describe_error(error, stack, program))
            if evaluate("__flush()"):
                continue
            sleep_ms = evaluate("__next_sleep()")
            if not isinstance(sleep_ms, (int, float)) or sleep_ms < 0:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("程序执行超时")
            if sleep_ms > 0:
                time.sleep(min(sleep_ms / 1000, remaining, 0.25))
                if time.monotonic() >= deadline:
                    raise TimeoutError("程序执行超时")
            evaluate("__wake_sleepers()")
        result = evaluate(
            "emitted ? JSON.stringify(output) : (__result !== undefined ? JSON.stringify(__result) : undefined)"
        )
        if not isinstance(result, str):
            raise ValueError("请用 emit(可序列化的值) 或 return 输出结果")
        pipe.send_bytes(b"=" + _bounded_output(result, output_limit))
    except Exception as exc:
        message = str(exc)
        try:
            pipe.send_bytes(b"!" + message[:2000].encode("utf-8", "replace"))
        except BrokenPipeError, EOFError, ConnectionResetError:
            pass  # 父进程已拒绝子调用并关闭管道。
    finally:
        pipe.close()


if __name__ == "__ptc__":
    run(
        globals()["pipe"],
        globals()["program"],
        globals().get("output_limit", 32768),
        globals().get("timeout"),
        globals().get("args"),
    )
