"""每次执行启动一个独立进程；只通过有长度上限的 JSON 字节帧与父进程通信。"""

import json
import re

_PREFIX_LINES = 2
_BOOT_FILE = "ptc-boot.js"
_USER_FILE = "ptc-user.js"
_FRAME_LINE = re.compile(r"^\s*at\s+(?:(?P<fn>.*?)\s+\()?(?P<file>[^\s:()]+):(?P<line>\d+):(?P<col>\d+)")
_PREFIX = "'use strict'; var __result, __error, __stack, __state = 'pending'; (async () => {\ntry { __result = await (async () => {\n"
_SUFFIX = "\n})(); __state = 'fulfilled'; }\ncatch (e) { __state = 'rejected'; __error = String(e); __stack = e && e.stack ? String(e.stack) : ''; }\n})();"

_BOOT = """
'use strict';
const request = (op, name, args) => JSON.parse(__call(JSON.stringify([op, name, args])));
// 限额与并行拒绝可以被脚本处理。未查看失败状态且未交付失败行时，不能把后续输出当成功。
const __uncheckedControls = new Set();
function __observeControl(row) {
    if (!['call_limit','query_limit','result_budget_exceeded','parallel_not_allowed'].includes(row.code)) return row;
    if (__uncheckedControls.size >= 256) throw new Error('未处理的调用失败过多，请检查返回状态');
    const issue = {message:row.error};
    __uncheckedControls.add(issue);
    return new Proxy(row, {
        get(target, key) {
            if (['ok','code','error','message','skipped_count','start_index'].includes(key)) __uncheckedControls.delete(issue);
            return Reflect.get(target,key);
        },
    });
}
function unwrap(reply) {
    if (!reply.ok) throw __observeControl(Object.assign(new Error(reply.error), {text:'',data:null,...reply}));
    return reply.value;
}
function outcome(reply) {
    if (!reply.ok) return __observeControl({text:'', data:null, ...reply});
    const value = reply.value;
    const row = {text:'', ...value, ok:true, error:null, data:value.data ?? value};
    // JS 运行时仍保留原数据。最终 JSON 去掉和 text 重复的 data.text，减少 Token。
    Object.defineProperty(row, 'toJSON', {value() {
        if (this.data === value) {
            const {data, ...fields} = this;
            return fields;
        }
        if (this.data && typeof this.data === 'object' && typeof this.data.text === 'string'
            && this.data.text && typeof this.text === 'string' && this.text.includes(this.data.text)) {
            return {...this, data:{...this.data, text:undefined}, data_text_included:'text'};
        }
        return {...this};
    }});
    return row;
}
let __ptc_call_limit_hit = false;
let __ptc_query_limit_hit = false;
let __ptc_result_limit_hit = false;
function __ptc_limit_reply(code, skipped_count = 1, start_index = 0) {
    const messages = {
        call_limit: '本次脚本已达到工具调用上限，已返回已完成结果',
        query_limit: '本次脚本已达到工具目录查询上限',
        result_budget_exceeded: '累计工具回传预算已用完，请输出已收集结果',
    };
    return {
        ok:false,
        code,
        error:messages[code],
        text:'',
        data:null,
        skipped_count,
        start_index,
    };
}
function __ptc_short_circuit(count = 1) {
    if (__ptc_result_limit_hit) return __ptc_limit_reply('result_budget_exceeded', count);
    if (__ptc_call_limit_hit) return __ptc_limit_reply('call_limit', count);
    return null;
}
function __ptc_remember_limits(reply) {
    const rows = Array.isArray(reply) ? reply : reply && Array.isArray(reply.value) ? reply.value : [reply];
    for (const row of rows) {
        if (!row || typeof row !== 'object') continue;
        if (row.code === 'call_limit') __ptc_call_limit_hit = true;
        if (row.code === 'query_limit') __ptc_query_limit_hit = true;
        if (row.code === 'result_budget_exceeded') __ptc_result_limit_hit = true;
    }
    return reply;
}
let collecting = false;
function invoke(name, args = {}, strict = false) {
    if (collecting) return {name, args};
    const limited = __ptc_short_circuit();
    if (limited) return strict ? unwrap(limited) : outcome(limited);
    const reply = __ptc_remember_limits(request('call', name, args));
    return strict ? unwrap(reply) : outcome(reply);
}
function parallel(jobs) {
    if (collecting || !Array.isArray(jobs)) throw new Error('并行需要非嵌套调用数组');
    if (!jobs.length) return [];
    const limited = __ptc_short_circuit(jobs.length);
    if (limited) return [outcome(limited)];
    let rows;
    collecting = true;
    try { rows = jobs.map(job => typeof job === 'function' ? job() : job); }
    finally { collecting = false; }
    const reply = __ptc_remember_limits(request('parallel', null, {jobs:rows}));
    if (!Array.isArray(reply)) {
        throw Object.assign(new Error((reply && reply.error) || '并行调用失败'), {code: reply && reply.code});
    }
    return reply.map(outcome);
}
function pagedResult(kind, value, count, truncated, next, legacy, error = null) {
    const result = {kind, value, count, truncated, next, error};
    for (const [key, item] of Object.entries(legacy)) {
        Object.defineProperty(result, key, {value:item, enumerable:false});
    }
    return result;
}
function readAll(options = {}) {
    const {path, maxLines = 2000, startline = 1} = options;
    if (typeof path !== 'string' || !path) throw new Error('readAll 需要 path');
    if (!Number.isInteger(maxLines) || maxLines < 1) throw new Error('readAll 的 maxLines 必须是正整数');
    if (!Number.isInteger(startline) || startline < 1) throw new Error('readAll 的 startline 必须是正整数');
    const parts = [];
    let cursor = startline, saved = 0, next = null, error = null;
    while (saved < maxLines) {
        const want = Math.min(500, maxLines - saved);
        const args = {path, startline: cursor, endline: cursor + want - 1};
        if (options.show_line_numbers) args.show_line_numbers = true;
        let page;
        try {
            page = tools.read(args);
        } catch (cause) {
            error = {code:cause.code || 'tool_error', message:String(cause.message || cause)};
            next = cursor;
            break;
        }
        const body = page.text ?? '';
        const got = page.line_count ?? (body === '' ? 0 : body.split('\\n').length);
        if (got) parts.push(body);
        saved += got;
        next = page.next_startline ?? null;
        if (next === null || got === 0 || next <= cursor) break;
        cursor = next;
    }
    const value = parts.join('\\n');
    return pagedResult('text', value, saved, next !== null, next, {text:value, lines:saved, next_startline:next}, error);
}
function globAll(options = {}) {
    const {total = 500, limit = 500, ...rest} = options;
    if (!rest.pattern) throw new Error('globAll 需要 pattern');
    if (!Number.isInteger(total) || total < 1) throw new Error('globAll 的 total 必须是正整数');
    const perPage = Number.isInteger(limit) && limit > 0 ? Math.min(500, limit) : 500;
    const items = [];
    let offset = rest.offset ?? 0, next = null, error = null;
    while (items.length < total) {
        let page;
        try {
            page = tools.glob({...rest, offset, limit: Math.min(perPage, total - items.length)});
        } catch (cause) {
            error = {code:cause.code || 'tool_error', message:String(cause.message || cause)};
            next = offset;
            break;
        }
        items.push(...(page.items || []));
        next = page.next_offset ?? null;
        if (next === null || next <= offset || items.length >= total) break;
        offset = next;
    }
    return pagedResult('items', items, items.length, next !== null, next, {items, next_offset:next}, error);
}
function listAll(options = {}) {
    const {total = 500, limit = 500, ...rest} = options;
    if (!Number.isInteger(total) || total < 1) throw new Error('listAll 的 total 必须是正整数');
    const perPage = Number.isInteger(limit) && limit > 0 ? Math.min(500, limit) : 500;
    const items = [];
    let offset = rest.offset ?? 0, next = null, error = null;
    while (items.length < total) {
        let page;
        try {
            page = tools.list({...rest, offset, limit: Math.min(perPage, total - items.length)});
        } catch (cause) {
            error = {code:cause.code || 'tool_error', message:String(cause.message || cause)};
            next = offset;
            break;
        }
        items.push(...(page.items || []));
        next = page.next_offset ?? null;
        if (next === null || next <= offset || items.length >= total) break;
        offset = next;
    }
    return pagedResult('items', items, items.length, next !== null, next, {items, next_offset:next}, error);
}
function budget() {
    const info = unwrap(__ptc_remember_limits(request('budget', null, {})));
    info.pending_calls = __pending.size;
    info.remaining_calls = Math.max(0, info.remaining_calls - info.pending_calls);
    if (info.remaining_calls === 0) __ptc_call_limit_hit = true;
    if (info.remaining_queries === 0) __ptc_query_limit_hit = true;
    if (info.remaining_result_bytes === 0) __ptc_result_limit_hit = true;
    return info;
}
// 单次桥接完成一整批调用。默认由宿主按工具声明自动选择并行或串行。
async function batch(name, rows, options = {}) {
    if (typeof name !== 'string' || !name || !Array.isArray(rows)) {
        throw new Error('tools.batch 需要工具名和参数数组');
    }
    const requested = options.concurrency;
    if (requested !== undefined && (!Number.isInteger(requested) || requested < 1 || requested > 8)) {
        throw new Error('tools.batch concurrency 必须为 1–8');
    }
    if (!rows.length) return [];
    const limited = __ptc_short_circuit(rows.length);
    if (limited) {
        const results = [outcome(limited)];
        if (options.settle === false) throw Object.assign(new Error(limited.error), results[0]);
        return results;
    }
    const reply = __ptc_remember_limits(request('batch', name, {
        jobs: rows.map(args => ({args})),
        concurrency: requested ?? null,
        settle: options.settle !== false,
    }));
    if (!reply.ok) throw Object.assign(new Error(reply.error), reply);
    const results = (reply.value || []).map(outcome);
    if (options.settle === false) {
        const failed = results.find(row => !row.ok);
        if (failed) {
            throw Object.assign(new Error(failed.error || '批次工具调用失败'), {
                ...failed,
                results,
                completed:results.filter(row => row.ok),
            });
        }
    }
    return results;
}
// sleep：登记唤醒时间，脚本让出控制权后由宿主按时等待再 resolve（计入超时/取消）。
const __sleepers = new Set();
const __batches = new Map();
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
    // 有在飞批次时按轮询间隔取结果，避免工具耗时拖住 sleep。
    if (__batches.size === 1 && !__sleepers.size) return 0; // 宿主 poll 已有等待上限
    if (__batches.size) best = best < 0 ? 10 : Math.min(best, 10);
    return best;
}
function __wake_sleepers() {
    const now = Date.now();
    for (const item of [...__sleepers]) {
        if (item.at <= now) { __sleepers.delete(item); item.resolve(); }
    }
}
// QuickJS 的 Python 绑定不提供 rejection 回调。只跟踪工具 Promise 及其派生链，
// await / allSettled / catch 负责接管错误，保留链尾无人处理的拒绝。
const __pending = new Map(), __unhandled = new Map();
let __seq = 0;
class ToolPromise extends Promise {
    static get [Symbol.species]() { return Promise; }
    constructor(executor) {
        super(executor);
        this.observed = false;
        super.then(undefined, e => { if (!this.observed) __unhandled.set(this, e); });
    }
    then(ok, fail) {
        this.observed = true;
        __unhandled.delete(this);
        const next = super.then(ok, fail);
        return new ToolPromise((resolve, reject) => next.then(resolve, reject));
    }
}
function defer(name, args = {}) {
    if (typeof name !== 'string' || !name) throw new Error('defer 需要工具名');
    const limited = __ptc_short_circuit();
    if (limited) {
        return new ToolPromise((resolve, reject) => reject(Object.assign(new Error(limited.error), outcome(limited))));
    }
    // 登记时固定 JSON 快照，循环复用参数不会改变已排队的写入目标。
    const snapshot = JSON.parse(serializeOutput(args));
    const id = ++__seq;
    return new ToolPromise((resolve, reject) => {
        __pending.set(id, {name, args:snapshot, resolve, reject, submitted:false});
    });
}
function __finish() {
    if (__pending.size) {
        const names = [...__pending.values()].map(job=>job.name).slice(0,4);
        throw new Error('存在未等待的子调用 ' + names.join(', ') + '，请使用 await 或 Promise.all');
    }
    if (__unhandled.size) {
        throw new Error('未处理的工具失败，请 await 并捕获异常：' + String(__unhandled.values().next().value));
    }
    if (!emitted && __result === undefined) throw new Error('脚本返回 undefined，请返回 JSON 值或调用 emit(value)');
    const result = emitted ? __emittedOutput() : serializeOutput(__result);
    if (__uncheckedControls.size) throw new Error('有未处理的调用失败：' + __uncheckedControls.values().next().value.message);
    return result;
}
function __settle(id, reply) {
    const item = __pending.get(id);
    if (!item) return;
    __pending.delete(id);
    if (reply.ok) item.resolve(outcome(reply));
    else item.reject(Object.assign(new Error(reply.error), outcome(reply)));
}
function __settle_batch(ids, replies) {
    const fallback = Array.isArray(replies) && replies.length ? replies[replies.length - 1] : replies;
    ids.forEach((id, i) => {
        let reply = Array.isArray(replies) ? (replies[i] || fallback) : replies;
        if (Array.isArray(replies) && i >= replies.length && fallback && fallback.skipped_count) {
            reply = {...fallback, start_index:i, skipped_count:1};
        }
        __settle(id, reply);
    });
}
function __flush() {
    const jobs = [];
    for (const [id, item] of __pending) {
        if (item.submitted) continue;
        item.submitted = true;
        jobs.push({id, name: item.name, args: item.args});
    }
    if (!jobs.length) return false;
    const reply = request('defer', null, {jobs});
    if (!reply.ok) {
        jobs.forEach(({id}) => __settle(id, reply));
        return true;
    }
    __batches.set(reply.value.batch, jobs.map(job => job.id));
    return true;
}
function __has_batches() {
    return __batches.size > 0;
}
function __poll() {
    if (!__batches.size) return false;
    let settled = false;
    for (const [batch, ids] of [...__batches]) {
        const reply = request('poll', null, {batch, wait:__batches.size === 1 && !__sleepers.size});
        if (!reply.ok) throw Object.assign(new Error(reply.error || '批次结果获取失败'), outcome(reply));
        if (!Array.isArray(reply.value)) continue;
        __batches.delete(batch);
        __ptc_remember_limits(reply.value);
        __settle_batch(ids, reply.value);
        settled = true;
    }
    return settled;
}
const tools = new Proxy(Object.create(null), {
    get(_, key) {
        if (key === 'call') return (name,args) => invoke(name,args);
        if (key === 'require') return (name,args) => invoke(name,args,true);
        if (key === 'parallel') return parallel;
        if (key === 'defer') return defer;
        if (key === 'batch') return batch;
        if (key === 'names') return () => __ptc_query_limit_hit
            ? unwrap(__ptc_limit_reply('query_limit'))
            : unwrap(__ptc_remember_limits(request('names', null, {})));
        if (key === 'schema') return name => __ptc_query_limit_hit
            ? unwrap(__ptc_limit_reply('query_limit'))
            : unwrap(__ptc_remember_limits(request('schema', name, {})));
        if (key === 'search') return query => __ptc_query_limit_hit
            ? unwrap(__ptc_limit_reply('query_limit'))
            : unwrap(__ptc_remember_limits(request('search', query, {})));
        if (key === 'readAll') return readAll;
        if (key === 'globAll') return globAll;
        if (key === 'listAll') return listAll;
        if (key === 'budget') return budget;
        if (key === 'artifact') return artifact;
        if (typeof key !== 'string' || key === 'then') return undefined;
        return args => invoke(key, args, true);
    }
});
function searchTools(query) {
    return __ptc_query_limit_hit
        ? unwrap(__ptc_limit_reply('query_limit'))
        : unwrap(__ptc_remember_limits(request('search', query, {})));
}
function describeTool(name) {
    return __ptc_query_limit_hit
        ? unwrap(__ptc_limit_reply('query_limit'))
        : unwrap(__ptc_remember_limits(request('schema', name, {})));
}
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
function serializeOutput(value) {
    try {
        const result = JSON.stringify(value, (key, item) => {
            if (typeof item === 'bigint') throw new TypeError('BigInt 输出请先转成字符串或安全整数');
            if (item instanceof Map) throw new TypeError('Map 输出请先转成 Array.from(map.entries())');
            if (item instanceof Set) throw new TypeError('Set 输出请先转成 Array.from(set)');
            return item;
        });
        if (typeof result !== 'string') throw new TypeError('输出值为 undefined，不能序列化为 JSON');
        return result;
    } catch (error) {
        const message = String(error);
        if (/circular reference|circular structure|cyclic object/i.test(message)) {
            throw new TypeError('输出包含循环引用，请转换为不含循环的普通对象');
        }
        throw error;
    }
}
function __utf8Length(value) {
    let bytes = 0;
    for (const character of value) {
        const code = character.codePointAt(0);
        bytes += code <= 0x7F ? 1 : code <= 0x7FF ? 2 : code <= 0xFFFF ? 3 : 4;
    }
    return bytes;
}
function __progressSnapshot(serialized) {
    const limit = __ptc_progress_limit;
    const originalBytes = __utf8Length(serialized);
    if (originalBytes + 256 <= limit) {
        return JSON.stringify({truncated:false, original_bytes:originalBytes, limit_bytes:limit, value:JSON.parse(serialized)});
    }
    let chars = Math.max(1, Math.floor((limit - 256) / 4));
    while (chars > 0) {
        let head = serialized.slice(0, chars);
        let tail = serialized.slice(-chars);
        if (/[\\uD800-\\uDBFF]$/.test(head)) head = head.slice(0, -1);
        if (/^[\\uDC00-\\uDFFF]/.test(tail)) tail = tail.slice(1);
        const event = {
            truncated:true,
            original_bytes:originalBytes,
            limit_bytes:limit,
            preview:head + '\\n…\\n' + tail,
            preview_omitted_bytes:Math.max(0, originalBytes - __utf8Length(head) - __utf8Length(tail)),
        };
        const payload = JSON.stringify(event);
        if (__utf8Length(payload) <= limit) return payload;
        chars = Math.floor(chars / 2);
    }
    return JSON.stringify({truncated:true, original_bytes:originalBytes, limit_bytes:limit});
}
let emitted = false, emittedParts = [], emitCount = 0;
function __emittedOutput() {
    return emitCount > 1 ? '[' + emittedParts.join(',') + ']' : emittedParts[0];
}
function emit(value) {
    if (value === undefined) throw new TypeError('emit(undefined) 不支持，请显式传 null');
    const serialized = serializeOutput(value);
    emitted = true;
    emittedParts.push(serialized);
    emitCount++;
    // 硬超时可能直接结束子进程，提前把有限的进度摘要交给父进程。
    if (!__uncheckedControls.size) __progress(__progressSnapshot(serialized));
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
        serialization_error = any(
            marker in first
            for marker in ("BigInt 输出", "Map 输出", "Set 输出", "输出包含循环引用", "输出值为 undefined")
        )
        if serialization_error:
            last_line = next(
                ((index, line.strip()) for index, line in reversed(list(enumerate(lines, 1))) if line.strip()),
                None,
            )
            if last_line:
                line_no, source = last_line
                return f"{first}\n  第 {line_no} 行: {source[:240]}（检查返回值序列化）"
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
    """Return valid JSON while keeping a short, useful head and tail preview."""
    encoded = result.encode()
    if len(encoded) <= limit:
        return encoded
    info = {
        "truncated": True,
        "original_bytes": len(encoded),
        "limit_bytes": limit,
        "message": f"输出截断，预算约 {(limit + 1023) // 1024} KiB，请缩小范围或先聚合",
        "preview": "",
        "preview_omitted_bytes": len(encoded),
    }
    piece_bytes = 2048
    while True:
        head = encoded[:piece_bytes].decode("utf-8", "ignore")
        tail = encoded[-piece_bytes:].decode("utf-8", "ignore") if piece_bytes else ""
        info["preview"] = head + ("\n…\n" + tail if tail else "")
        info["preview_omitted_bytes"] = max(0, len(encoded) - len(head.encode()) - len(tail.encode()))
        bounded = json.dumps(info, ensure_ascii=False).encode()
        if len(bounded) <= limit:
            return bounded
        if piece_bytes == 0:
            raise ValueError("输出预算过小，无法生成截断摘要")
        piece_bytes //= 2


def run(pipe, program, output_limit=32768, timeout=None, args=None, boot=None):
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
            if not isinstance(frame, str):
                return
            payload = frame.encode("utf-8", "replace")
            snapshot_limit = min(output_limit, 8 * 1024)
            if len(payload) > snapshot_limit:
                payload = _bounded_output(frame, snapshot_limit)
            pipe.send_bytes(b"~" + payload)

        vm = quickjs.Context()
        # QuickJS time limits disable Python callbacks; the parent enforces the deadline and kills this process.
        vm.set_memory_limit(64 * 1024 * 1024)
        vm.set_max_stack_size(256 * 1024)
        vm.set("__ptc_progress_limit", min(output_limit, 8 * 1024))
        vm.add_callable("__call", call)
        vm.add_callable("__image", image)
        vm.add_callable("__artifact", artifact_frame)
        vm.add_callable("__progress", progress)
        vm.eval_bytecode(boot if boot is not None else vm.compile(_BOOT, _BOOT_FILE))
        if args is not None:
            vm.set("args", vm.parse_json(json.dumps(args, ensure_ascii=False)))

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
            state = vm.eval("__state")
            if state == "rejected":
                raise ValueError(_describe_error(vm.eval("__error"), vm.eval("__stack"), program))
            if state == "fulfilled":
                # 脚本已结束：继续收取已提交批次的回帧，未提交的 pending 留给 __finish 报错。
                if evaluate("__poll()"):
                    continue
                if not evaluate("__has_batches()"):
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("程序执行超时")
                time.sleep(min(0.01, remaining))
                continue
            if evaluate("__flush()"):
                continue
            if evaluate("__poll()"):
                continue
            sleep_ms = evaluate("__next_sleep()")
            if not isinstance(sleep_ms, (int, float)) or sleep_ms < 0:
                raise ValueError("主 Promise 未完成，已无可运行的工具或定时器，请检查 await 和 resolve")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("程序执行超时")
            if sleep_ms > 0:
                time.sleep(min(sleep_ms / 1000, remaining, 0.25))
                if time.monotonic() >= deadline:
                    raise TimeoutError("程序执行超时")
            evaluate("__wake_sleepers()")
        result = evaluate("__finish()")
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


def _launch_workers(control_fd, idle):
    """单线程独立解释器只预加载依赖。每次收一个新管道，执行进程独占该管道。"""
    import os
    import signal
    import socket
    import sys
    import sysconfig
    from multiprocessing.connection import Connection

    # -I -S 禁止用户路径、.pth 与 sitecustomize 在 fork 前加载桌面依赖或启动线程。
    sys.path.extend((sysconfig.get_path("purelib"), sysconfig.get_path("platlib")))
    import quickjs

    # 仅保留固定引导代码的字节码，编译用的临时上下文不跨 fork。
    boot = quickjs.Context().compile(_BOOT, _BOOT_FILE)
    with socket.socket(fileno=control_fd) as control:
        while True:
            control.settimeout(idle)
            try:
                request, fds, _, _ = socket.recv_fds(control, 1, 1)
            except OSError:
                return
            if request != b"+" or len(fds) != 1:
                return
            control.setblocking(True)
            with Connection(fds[0]) as pipe:
                pid = os.fork()
                if pid == 0:
                    try:
                        control.close()
                        code, limit, timeout, args = json.loads(pipe.recv_bytes(2 * 1024 * 1024))
                        # 启动器异常消失时，纯 JS 死循环也有最终退出期限。
                        signal.signal(signal.SIGALRM, signal.SIG_DFL)
                        signal.alarm(timeout + 2)
                        run(pipe, code, limit, timeout, args, boot)
                    finally:
                        os._exit(0)
            try:
                control.sendall(b"+")
                if control.recv(1) != b"-":
                    return
            finally:
                # 宿主收到结果、取消、超时或断开时，回收本次执行进程后才接受下一项。
                if not os.waitpid(pid, os.WNOHANG)[0]:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    os.waitpid(pid, 0)
            control.sendall(b"-")


if __name__ == "__main__":
    import sys

    _launch_workers(int(sys.argv[1]), float(sys.argv[2]))


if __name__ == "__ptc__":
    run(
        globals()["pipe"],
        globals()["program"],
        globals().get("output_limit", 32768),
        globals().get("timeout"),
        globals().get("args"),
    )
