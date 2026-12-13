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
const tools = new Proxy(Object.create(null), {
    get(_, key) {
        if (key === 'call') return (name,args) => invoke(name,args);
        if (key === 'require') return (name,args) => invoke(name,args,true);
        if (key === 'parallel') return parallel;
        if (key === 'names') return () => unwrap(request('names', null, {}));
        if (key === 'schema') return name => unwrap(request('schema', name, {}));
        if (typeof key !== 'string' || key === 'then') return undefined;
        return args => invoke(key, args, true);
    }
});
let emitted = false, output;
function emit(value) { emitted = true; output = value; }
"""


def run(pipe, program):
    try:
        import quickjs

        def call(frame):
            if not isinstance(frame, str) or len(frame) > 16384:
                raise ValueError("请求过长")
            pipe.send_bytes(b"?" + frame.encode())
            return pipe.recv_bytes(9 * 1024 * 1024).decode()

        vm = quickjs.Context()
        vm.set_memory_limit(32 * 1024 * 1024)
        vm.set_max_stack_size(256 * 1024)
        vm.add_callable("__call", call)
        vm.eval(_BOOT)
        vm.eval("'use strict'; (() => {\n" + program + "\n})();")
        result = vm.eval("emitted ? JSON.stringify(output) : undefined")
        if not isinstance(result, str):
            raise ValueError("请用 emit(可序列化的值) 输出结果")
        if len(result.encode()) > 32768:
            raise ValueError("输出超过 32 KiB，请先聚合或筛选")
        pipe.send_bytes(b"=" + result.encode())
    except Exception as exc:
        try:
            pipe.send_bytes(b"!" + str(exc)[:500].encode("utf-8", "replace"))
        except BrokenPipeError, EOFError, ConnectionResetError:
            pass  # 父进程已拒绝子调用并关闭管道。
    finally:
        pipe.close()


if __name__ == "__ptc__":
    run(globals()["pipe"], globals()["program"])
