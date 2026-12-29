"""跨语言独立服务。业务只需实现操作函数，通信与错误处理由入口统一完成。"""

_JS_RESERVED = frozenset(
    (
        "arguments await break case catch class const continue debugger default delete do else enum eval export "
        "extends false finally for function if implements import in instanceof interface let new null package "
        "private protected public return static super switch this throw true try typeof var void while with yield"
    ).split()
)

_PING = """export function {signature} {
  return "pong"
}
"""

_SUMMARIZE = """// 每次只处理一批数字。调用端可以逐批合并 count、sum、min、max。
export function {signature} {
  if (!Array.isArray(values)) throw new TypeError()
  let sum = 0, min = null, max = null
  for (const n of values) {
    if (!Number.isFinite(n)) throw new TypeError()
    sum += n
    if (!Number.isFinite(sum)) throw new RangeError()
    if (min === null || n < min) min = n
    if (max === null || n > max) max = n
  }
  return { count: values.length, sum, min, max }
}
"""

_MAIN = r"""// 在 actions.mjs 导出业务函数。标准输出留给宿主协议，调试信息写入标准错误。
import { once } from "node:events"
import * as actions from "./actions.mjs"

const handlers = new Map(Object.entries(actions))
for (const handler of handlers.values()) {
  if (typeof handler !== "function") throw new TypeError("Only export service functions")
}
const limit = 4 * 1024 * 1024
const decoder = new TextDecoder("utf-8", { fatal: true })

async function send(id, ok, value) {
  const line = JSON.stringify([id, ok, value])
  if (Buffer.byteLength(line) > limit) throw new RangeError()
  if (!process.stdout.write(line + "\n")) await once(process.stdout, "drain")
}

async function dispatch(frame) {
  const message = JSON.parse(decoder.decode(frame))
  if (!Array.isArray(message) || message.length !== 4) throw new TypeError()
  const [id, op, args, kwargs] = message
  if (!Number.isSafeInteger(id) || id <= 0) throw new TypeError()
  try {
    // JavaScript 通过位置参数或单个对象接收输入，不静默丢弃关键字参数。
    if (!Array.isArray(args) || !kwargs || typeof kwargs !== "object" ||
        Array.isArray(kwargs) || Object.keys(kwargs).length) throw new TypeError()
    if (op === "@health") return send(id, true, true)
    const handler = handlers.get(op)
    if (typeof handler !== "function") throw new TypeError()
    await send(id, true, await handler(...args))
  } catch (error) {
    await send(id, false, error instanceof RangeError ? "RangeError" :
      error instanceof TypeError ? "TypeError" : "Error")
  }
}

await send(0, true, [...handlers.keys()])
// 在解析 JSON 之前限制帧长，串行等待每个请求完成，避免积压未完成的任务。
let chunks = [], size = 0
for await (const chunk of process.stdin) {
  let start = 0
  while (start < chunk.length) {
    const end = chunk.indexOf(10, start)
    const part = chunk.subarray(start, end === -1 ? chunk.length : end)
    size += part.length
    if (size > limit) throw new RangeError()
    chunks.push(part)
    if (end === -1) break
    await dispatch(Buffer.concat(chunks, size))
    chunks = []
    size = 0
    start = end + 1
  }
}
if (size) throw new SyntaxError()
"""


def node_template(
    name: str, *, data: bool = False, action: str | None = None, typescript: bool = False
) -> tuple[dict, dict[str, str], str]:
    """生成无 npm 依赖的服务，操作名、能力和契约来自同一项定义。"""
    default = "summarize" if data else "ping"
    action = action or default
    if action in _JS_RESERVED:
        raise ValueError("请换用不与 JavaScript 关键字冲突的操作名")
    cid = f"service.{name}:{action}"
    contract = {
        "summary": "汇总一批有限数字的数量、总和、最小值和最大值" if data else "检查服务是否可用",
        "version": 1,
        "signature": "(values)" if data else "()",
    }
    manifest = {
        "name": name,
        "version": "0.1.0",
        "type": "user",
        "api_version": 2,
        "components": {"services": True},
        "capabilities": [cid],
        "service_contracts": {cid: contract},
        "service_process": {
            "actions": [action],
            "stdio": {"runtime": "node", "entry": "main.mjs"},
            "idle_timeout_ms": 30000,
            "restart_limit": 2,
        },
    }
    # 同一个通信入口负责分帧、背压与健康检查。只有业务模块和签名随语言切换。
    module = "actions.mts" if typescript else "actions.mjs"
    if data:
        signature = "(values: readonly number[])" if typescript else "(values)"
    else:
        signature = "(): string" if typescript else "()"
    source = (_SUMMARIZE if data else _PING).replace("{signature}", action + signature, 1)
    files = {"services/main.mjs": _MAIN.replace("actions.mjs", module), f"services/{module}": source}
    return manifest, files, cid


_SWIFT = """import Foundation

// args 为位置参数，返回 JSON 兼容值，nil 表示拒绝本次调用。
func handle(_ args: [Any]) -> Any? {
    guard args.isEmpty else { return nil }
    return "pong"
}

func send(_ id: Int, _ ok: Bool, _ result: Any) {
    guard var data = try? JSONSerialization.data(withJSONObject: [id, ok, result]),
          data.count <= 4 * 1024 * 1024 else { exit(1) }
    data.append(10)
    FileHandle.standardOutput.write(data)
}

send(0, true, ["__ACTION__"])
while let line = readLine() {
    guard line.utf8.count <= 4 * 1024 * 1024,
          let parts = try? JSONSerialization.jsonObject(with: Data(line.utf8)) as? [Any],
          parts.count == 4, let id = parts[0] as? Int, let op = parts[1] as? String,
          let args = parts[2] as? [Any], let kwargs = parts[3] as? [String: Any] else { exit(1) }
    if !kwargs.isEmpty {
        send(id, false, "InvalidArguments")
    } else if op == "@health" && args.isEmpty {
        send(id, true, true)
    } else if op == "__ACTION__", let result = handle(args) {
        send(id, true, result)
    } else {
        send(id, false, "InvalidArguments")
    }
}
"""


def swift_template(name, action):
    from drifox_zero.capabilities.catalog import service_owner

    cid = f"service.{name}:{action}"
    if service_owner(cid) != name:
        raise ValueError("无效的 Swift 服务操作名")
    manifest = {
        "name": name,
        "version": "0.1.0",
        "type": "user",
        "api_version": 2,
        "components": {"services": True},
        "capabilities": [cid],
        "service_contracts": {cid: {"summary": "检查服务是否可用", "version": 1, "signature": "()"}},
        "service_process": {
            "actions": [action],
            "stdio": {"runtime": "swift", "entry": "main.swift"},
            "timeout_ms": 15000,
            "idle_timeout_ms": 30000,
            "restart_limit": 2,
        },
    }
    return manifest, {"services/main.swift": _SWIFT.replace("__ACTION__", action)}, cid
