// 在 actions.mts 导出业务函数。标准输出留给宿主协议，调试信息写入标准错误。
import { once } from "node:events"
import * as actions from "./actions.mts"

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
