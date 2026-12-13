"""每次执行启动一个独立进程；只通过有长度上限的 JSON 字节帧与父进程通信。"""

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


def run(pipe, program, output_limit=32768):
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
        vm.eval(
            "'use strict'; var __result, __error; (async () => {\n"
            "try { __result = await (async () => {\n" + program + "\n})(); }\n"
            "catch (e) { __error = String(e); }\n"
            "})();"
        )
        # 驱动 Promise 队列：脚本每次让出控制权后，把登记的 defer 调用批量交给宿主。
        while True:
            while vm.execute_pending_job():
                pass
            error = vm.eval("__error")
            if error:
                raise ValueError(error)
            if not vm.eval("__flush()"):
                break
        result = vm.eval(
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
        try:
            pipe.send_bytes(b"!" + str(exc)[:500].encode("utf-8", "replace"))
        except BrokenPipeError, EOFError, ConnectionResetError:
            pass  # 父进程已拒绝子调用并关闭管道。
    finally:
        pipe.close()


if __name__ == "__ptc__":
    run(globals()["pipe"], globals()["program"], globals().get("output_limit", 32768))
