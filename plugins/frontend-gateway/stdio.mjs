/** 仅供 Node 或 Electron 主进程使用。调用方负责创建子进程和限制渲染进程的 IPC 权限。 */
import { createInterface } from "node:readline"
import { Sessions } from "./client.mjs"

export async function connectProcess(child, features) {
  const lines = createInterface({ input: child.stdout, crlfDelay: Infinity })
  const replies = new Map()
  const ready = new Promise((resolve, reject) => {
    const fail = error => {
      reject(error)
      for (const entry of replies.values()) entry.reject(error)
      replies.clear()
    }
    child.once("error", fail)
    child.stdin.on("error", fail)
    lines.once("close", () => fail(new Error("Frontend transport closed")))
    lines.on("line", line => {
      try {
        const reply = JSON.parse(line)
        if (reply.type === "ready" && reply.transport === "stdio") {
          resolve()
        } else {
          replies.get(reply.id)?.resolve(reply)
          replies.delete(reply.id)
        }
      } catch (error) {
        fail(error)
      }
    })
  })
  await ready
  const client = new Sessions((request, signal) => new Promise((resolve, reject) => {
    if (!child.stdin.writable) return reject(new Error("Process exited"))
    signal?.throwIfAborted()
    const abort = () => {
      replies.delete(request.id)
      reject(signal.reason)
    }
    signal?.addEventListener("abort", abort, { once: true })
    const settle = fn => value => {
      signal?.removeEventListener("abort", abort)
      fn(value)
    }
    replies.set(request.id, { resolve: settle(resolve), reject: settle(reject) })
    child.stdin.write(JSON.stringify(request) + "\n")
  }), features)
  // 管道上的命令按顺序处理，缩短空闲事件等待，让后续取消命令及时到达。
  const events = client.events.bind(client)
  client.events = (sid, after, options) => events(sid, after, { wait: 150, ...options })
  return client
}
