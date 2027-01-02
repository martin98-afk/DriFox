// @ts-check
import { Sessions } from "../../plugins/frontend-gateway/client.mjs"

const sid = "synthetic"
const status = { session_id: sid, seq: 2, request_id: "", running: false, queued: 0, busy: false }
/** @satisfies {import("../../plugins/frontend-gateway/client.mjs").Snapshot} */
const snapshot = {
  ...status, title: "样例", messages: [], stream: {}, pending: null, subagent_mail: [],
  project: "示例", agent: "build", model_name: "test", config_id: "fake", message_count: 0, usage: { from_api: null },
}
/** @type {import("../../plugins/frontend-gateway/client.mjs").Request[]} */
const requests = []
const client = new Sessions(async request => {
  requests.push(request)
  const { id } = request
  if (request.method === "session.events") {
    return { id, result: { resync: true, events: [] } }
  }
  if (request.method === "session.state" && request.params.query === "protocol") {
    return { id, result: { version: 1, features: ["question", "permission"], commands: [] } }
  }
  return { id, result: snapshot }
}, ["question", "permission"])

await client.handshake()
await client.options("example")
await client.list()
await client.open({ session_id: sid })
await client.status(sid)
await client.excerpt(sid)
await client.chatPage(sid, { before: 12, tail: 5, version: "v" })
await client.start("你好", "first", { model: { config_id: "fake" } })
await client.send(sid, "继续", "second", [{ type: "text", data: "附件" }])
await client.answer(sid, "second", "question", "答案")
await client.permission(sid, "second", "approval", "deny", "测试")
await client.interject(sid, "second", "third", "插话")
await client.withdraw(sid, "second", "third", "插话")
await client.stop(sid, "second")
await client.rename(sid, "标题")
await client.pin(sid, true)
await client.move(sid, "示例")
await client.configure(sid, { agent: "build" })
await client.branch(sid, 1, 2)
await client.truncate(sid, 1, 2)
await client.undo(sid, 3)
await client.deleteRound(sid, 0, "v")
await client.rewindRound(sid, 0, "v")
const { value } = await client.events(sid, 9, { wait: 0 }).next()
if (!value || !("snapshot" in value) || value.snapshot.seq !== value.seq) throw Error("resync")
await client.clear(sid)
await client.close(sid)
console.log(JSON.stringify({ requests, value }))

// 仅编译负例，不发出请求。
function invalid() {
  // @ts-expect-error 只能传选择标识
  client.configure(sid, { model: { api_key: "invalid" } })
  // @ts-expect-error 消息不能传文件路径
  client.send(sid, "", "", [{ type: "text", path: "invalid" }])
  // @ts-expect-error 无任意方法入口
  client.call("unknown", {})
  // @ts-expect-error 非法决策
  client.permission(sid, "second", "approval", "always")
}
