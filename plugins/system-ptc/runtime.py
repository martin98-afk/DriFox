"""每次执行启动一个独立进程；只通过有长度上限的 JSON 字节帧与父进程通信。"""

import re

_PREFIX_LINES = 2
_FRAME_LINE = re.compile(r"^\s*at\s+(?:(?P<fn>.*?)\s+\()?<input>:(?P<line>\d+):(?P<col>\d+)")
_PREFIX = (
    "'use strict'; var __result, __error, __stack; (async () => {\n"
    "try { __result = await (async () => {\n"
)
_SUFFIX = (
    "\n})(); }\n"
    "catch (e) { __error = String(e); __stack = e && e.stack ? String(e.stack) : ''; }\n"
    "})();"
)

_BOOT = """
'use strict';
const request = (op, name, args) => JSON.parse(__call(JSON.stringify([op, name, args])));
function unwrap(reply) {
    if (!reply.ok) throw Object.assign(new Error(reply.error), {code:reply.code});
    return reply.value;
}
function outcome(reply) {
    if (!reply.ok) return reply;
    const value = reply.value;
    return {...value, ok:true, error:null, data:value.data ?? value};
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
    return request('parallel', null, {jobs:rows}).map(outcome);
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
function budget() { return unwrap(request('budget', null, {})); }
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
function __settle(id, payload) {
    const item = __pending.get(id);
    if (!item) return;
    __pending.delete(id);
    const reply = JSON.parse(payload);
    if (reply.ok) item.resolve(outcome(reply));
    else item.reject(Object.assign(new Error(reply.error), {code:reply.code}));
}
function __flush() {
    const jobs = [];
    for (const [id, item] of __pending) jobs.push({id, name: item.name, args: item.args});
    if (!jobs.length) return false;
    const replies = unwrap(request('defer', null, {jobs}));
    for (let i = 0; i < jobs.length; i++) __settle(jobs[i].id, JSON.stringify(replies[i]));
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
function emit(value) { emitted = true; output = value; }
function text(value) { emitted = true; output = String(value); }
function image(block) {
    if (!block) throw new Error('image 需要图片块或 data URI');
    __image(JSON.stringify(block));
}
"""


def _describe_error(message, stack, program):
    """把 QuickJS 的 <input> 行号换算回用户脚本，并附上出错行源码与调用帧。"""
    lines = (program or "").split("\n")
    frames = []
    for row in (stack or "").splitlines():
        match = _FRAME_LINE.match(row)
        if not match:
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
    chain = [
        f"{fn} 第 {n} 行" if fn and fn not in ("<eval>", "<anonymous>") else f"第 {n} 行"
        for fn, n in frames[:6]
    ]
    if len(chain) > 1:
        detail.append("  调用帧: " + " ← ".join(chain))
    return "\n".join(detail)


def _last_emit(vm):
    try:
        raw = vm.eval(
            "typeof emitted !== 'undefined' && emitted ? "
            "(function(){try{return JSON.stringify(output)}catch(e){return ''}})() : ''"
        )
    except Exception:
        return ""
    return raw if isinstance(raw, str) else ""


def run(pipe, program, output_limit=32768):
    vm = None
    booted = False
    try:
        import json

        import quickjs

        def call(frame):
            if not isinstance(frame, str) or len(frame) > 16384:
                raise ValueError("请求过长")
            pipe.send_bytes(b"?" + frame.encode())
            return pipe.recv_bytes(9 * 1024 * 1024).decode()

        def image(frame):
            if not isinstance(frame, str) or len(frame) > 2 * 1024 * 1024:
                raise ValueError("图片超过 2 MiB")
            pipe.send_bytes(b"#" + frame.encode())

        vm = quickjs.Context()
        vm.set_memory_limit(32 * 1024 * 1024)
        vm.set_max_stack_size(256 * 1024)
        vm.add_callable("__call", call)
        vm.add_callable("__image", image)
        vm.eval(_BOOT)
        booted = True

        def evaluate(source):
            try:
                return vm.eval(source)
            except Exception as exc:
                if exc.__class__.__name__ == "JSException":
                    raise ValueError(_describe_error(str(exc), str(exc), program)) from exc
                raise

        evaluate(_PREFIX + program + _SUFFIX)
        # 驱动 Promise 队列：脚本每次让出控制权后，把登记的 defer 调用批量交给宿主。
        while True:
            while vm.execute_pending_job():
                pass
            error = vm.eval("__error")
            if error:
                stack = vm.eval("__stack") or ""
                raise ValueError(_describe_error(error, stack, program))
            if not evaluate("__flush()"):
                break
        result = evaluate(
            "emitted ? JSON.stringify(output) : "
            "(__result !== undefined ? JSON.stringify(__result) : undefined)"
        )
        if not isinstance(result, str):
            raise ValueError("请用 emit(可序列化的值) 或 return 输出结果")
        encoded = result.encode()
        if len(encoded) > output_limit:
            head = encoded[:output_limit].decode("utf-8", "ignore")
            result = json.dumps(
                f"[输出截断] 原始 {len(encoded)} 字节，只保留前 {output_limit} 字节；请缩小范围或先聚合。\n{head}",
                ensure_ascii=False,
            )
        pipe.send_bytes(b"=" + result.encode())
    except Exception as exc:
        message = str(exc)
        if booted:
            tail = _last_emit(vm)
            if tail:
                message += f"\n失败前最后一次 emit：{tail[:500]}" + ("…" if len(tail) > 500 else "")
        try:
            pipe.send_bytes(b"!" + message[:2000].encode("utf-8", "replace"))
        except BrokenPipeError, EOFError, ConnectionResetError:
            pass  # 父进程已拒绝子调用并关闭管道。
    finally:
        pipe.close()


if __name__ == "__ptc__":
    run(globals()["pipe"], globals()["program"], globals().get("output_limit", 32768))
