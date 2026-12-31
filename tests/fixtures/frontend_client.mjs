/** 在独立 JavaScript 进程中运行。此客户端不依赖 Python 包或桌面组件。 */
import assert from "node:assert/strict"
import { spawn } from "node:child_process"
import { once } from "node:events"
import { createInterface } from "node:readline"
import { randomBytes } from "node:crypto"
import { readFile, writeFile } from "node:fs/promises"
import { setTimeout as delay } from "node:timers/promises"
import { httpSessionClient } from "../../plugins/frontend-gateway/client.mjs"
import { connectProcess } from "../../plugins/frontend-gateway/stdio.mjs"

const expected = await readFile("expected.txt", "utf8")
const features = ["question", "permission"]

async function waitForSave(client, sid) {
  // 终态与会话保存并行。查询轻量状态，避免长会话循环传输全文。
  for (let i = 0; i < 250; i++) {
    if (!(await client.status(sid)).busy) return
    await delay(20)
  }
  assert.fail("会话没有在限定时间内完成保存")
}

async function desktopProcess() {
  const child = spawn(process.env.PYTHON, ["cli.py", "serve", "--stdio"], { stdio: ["pipe", "pipe", "inherit"] })
  const exited = once(child, "exit")
  try {
    const client = await connectProcess(child, features)
    assert.equal((await client.handshake()).version, 1)
    const compacted = await readFile("context-sid", "utf8").catch(() => "")
    if (compacted) {
      await client.open({ session_id: compacted })
      const restored = await client.state(compacted)
      assert.equal(restored.usage.prompt_tokens, 14125)
      assert.equal(restored.usage.from_api, true)
      assert.equal(restored.usage.compaction.active, true)
      assert.ok(restored.usage.used_tokens < 20000)
      await client.close(compacted)
    }
    const mailSid = await readFile("mail-sid", "utf8").catch(() => "")
    if (mailSid) {
      await client.open({session_id: mailSid})
      const { subagent_mail, messages } = await client.state(mailSid)
      assert.deepEqual(subagent_mail.map(item => item.mail.kind), ["report", "report", "question", "final"])
      assert.equal(subagent_mail[2].mail.answered, true)
      assert.equal(messages.filter(m => m.role === "user").length, 1)
      await client.close(mailSid)
    }
    const sid = await readFile("sid", "utf8")
    const rows = await client.list()
    assert.equal(rows.some(row => row.session_id === sid), true, JSON.stringify(rows))
    const { session_id } = await client.open({ session_id: sid })
    assert.equal(session_id, sid)
    const resumed = await client.state(sid)
    assert.equal(resumed.messages.at(-1)?.content, expected)
    assert.equal(resumed.running, false)
    assert.ok((await client.excerpt(sid)).content.includes(expected))
    const reset = await client.events(sid, 99999).next()
    assert.equal(reset.value.type, "snapshot")
    assert.equal(reset.value.seq, resumed.seq)
    const cursor = resumed.seq
    const { request_id } = await client.send(sid, "跨进程继续", "turn-2")
    for await (const event of client.events(sid, cursor)) {
      if (event.type === "run_finished") {
        assert.equal(event.request_id, request_id)
        assert.equal(event.ok, true)
        break
      }
    }
    const after = await client.state(sid)
    assert.equal(after.messages.filter(m => m.role === "assistant").length, 2)
    assert.equal(after.messages.at(-1).content, expected)
    await waitForSave(client, sid)
    const source = await client.state(sid)
    const branch = await client.branch(sid, 2, source.seq, "独立前端分支")
    const branchId = branch.session_id
    const copy = await client.state(branchId)
    assert.equal(copy.messages.length, 2)
    const cut = await client.truncate(branchId, 1, copy.seq)
    const changed = await client.events(branchId, copy.seq).next()
    assert.equal(changed.value.type, "session_changed")
    assert.equal(changed.value.action, "truncate")
    assert.equal((await client.state(branchId)).messages.length, 1)
    await client.undo(branchId, cut.seq)
    assert.equal((await client.state(branchId)).messages.length, 2)
    await client.rename(branchId, "恢复后的分支")
    assert.equal((await client.state(branchId)).title, "恢复后的分支")
    assert.equal((await client.state(sid)).messages.length, after.messages.length)
    await client.close(branchId)
    console.log(JSON.stringify({ stdio: true, resumed: true, messages: after.messages.length }))
  } finally {
    child.stdin.end()
    const [code] = await exited
    assert.equal(code, 0)
  }
}

async function mobile(url) {
  const token = process.env.DRIFOX_FRONTEND_TOKEN
  const getClient = () => httpSessionClient(url, token, features)
  const client = getClient()
  const wrong = httpSessionClient(url, "invalid")
  await assert.rejects(() => wrong.handshake(), /401/)
  const origin = await fetch(url, { method: "POST", headers: { Origin: "https://example.invalid", Authorization: "Bearer " + token } })
  assert.equal(origin.status, 403)
  const protocol = await client.handshake()
  assert.equal(protocol.version, 1)
  await assert.rejects(() => client.call("model.config", {}), { code: "invalid_request" })
  const options = await client.options()
  const config_id = options.providers[0].id
  assert.ok(config_id)
  assert.equal(options.providers[0].provider_name, "openai")
  assert.equal(options.models.length > 0, true)
  assert.equal(options.agents.includes("build"), true)
  assert.doesNotMatch(JSON.stringify(options), /smoke-local|API_KEY|API_URL/)
  const { session_id: sid } = await client.open({ title: "客户端验收", model: { config_id } })
  const { session_id: other } = await client.open({ title: "取消验收" })
  await assert.rejects(() => client.configure(sid, { model: { provider_name: "missing" } }), { code: "invalid_request" })
  await assert.rejects(() => client.configure(sid, { model: { config_id, provider_name: "missing" } }), { code: "invalid_request" })
  assert.ok((await client.configure(sid, { model: { provider_name: "openai" }, agent: "build" })).accepted)
  assert.equal((await client.state(sid)).model.config_id, config_id)
  assert.notEqual(sid, other)
  await assert.rejects(() => client.state("missing"), { code: "session_unavailable" })
  await assert.rejects(() => client.open({ session_id: "missing" }), { code: "session_unavailable" })
  await assert.rejects(() => client.excerpt("missing"), { code: "session_unavailable" })
  const first = await client.state(sid)
  assert.equal(first.running, false)
  const receipt = await client.send(sid, "测试独立前端", "turn-1")
  assert.deepEqual(await client.send(sid, "测试独立前端", "turn-1"), receipt)
  await assert.rejects(() => client.send(sid, "不能复用请求号", "turn-1"), { code: "invalid_request" })
  await assert.rejects(() => client.command(sid, "stop", { request_id: false }), { code: "invalid_request" })
  let seq = first.seq, stream = ""
  for await (const event of client.events(sid, seq)) {
    assert.equal(event.session_id, sid)
    assert.equal(event.seq, ++seq)
    if (event.type === "stream_chunk") {
      stream += event.text
      assert.equal(event.request_id, receipt.request_id)
      break
    }
    assert.notEqual(event.type, "error", JSON.stringify(event))
  }
  await writeFile("data/inbox", "start")
  const second = getClient()
  await second.handshake()
  await second.open({ session_id: sid })
  const snapshot = await second.state(sid)
  assert.equal(snapshot.running, true)
  assert.ok(snapshot.stream.text.startsWith(stream))
  assert.equal((await second.status(sid)).busy, true)
  await assert.rejects(() => second.close(sid), { code: "session_busy" })
  seq = snapshot.seq
  stream = snapshot.stream.text
  for await (const event of second.events(sid, seq)) {
    assert.equal(event.seq, ++seq)
    if (event.type === "stream_chunk") stream += event.text
    if (event.type === "run_finished") {
      assert.equal(event.ok, true)
      assert.equal(event.request_id, receipt.request_id)
      break
    }
  }
  assert.equal(stream, expected)
  assert.deepEqual(await second.send(sid, "测试独立前端", "turn-1"), receipt)
  const after = await second.state(sid)
  assert.equal(after.running, false)
  assert.equal(after.messages.at(-1)?.content, expected)
  assert.equal(after.messages.filter(m => m.role === "user").length, 1)
  assert.doesNotMatch(JSON.stringify(after), /smoke-local|API_KEY|API_URL/)
  const excerpt = await second.excerpt(sid)
  assert.equal(excerpt.session_id, sid)
  assert.equal(excerpt.content_type, "text/plain")
  assert.ok(excerpt.content.includes("测试独立前端") && excerpt.content.includes(expected))
  await writeFile("sid", sid)
  const cancel = await second.send(other, "中断测试", "cancel-me")
  let cancelled = false
  for await (const event of second.events(other, 0)) {
    if (event.type === "stream_chunk" && !cancelled) {
      assert.equal((await second.stop(other, "stale")).accepted, false)
      assert.equal((await second.stop(other, cancel.request_id)).accepted, true)
      cancelled = true
    }
    if (event.type === "run_stopped") break
    assert.notEqual(event.type, "run_finished", JSON.stringify(event))
  }
  assert.equal(cancelled, true)
  assert.equal((await second.state(other)).running, false)
  for (let i = 0; i < 250; i++) {
    if (await readFile("data/delivered", "utf8").catch(() => "")) break
    await delay(50)
  }
  assert.equal(await readFile("data/outbox", "utf8"), expected)
  const imSid = await readFile("data/delivered", "utf8")
  assert.notEqual(imSid, sid)
  await assert.rejects(() => second.open({ session_id: imSid }), { code: "session_unavailable" })
  assert.equal((await second.list()).some(row => row.session_id === imSid), false)
  await compression(second)
  await interactive(second)
  const basic = httpSessionClient(url, token)
  const {session_id: simple} = await basic.open({title: "纯文本前端"})
  await basic.send(simple, "verify-text-only", "plain")
  for await (const event of basic.events(simple)) {
    assert.ok(!["question_requested", "permission_requested", "error"].includes(event.type), JSON.stringify(event))
    if (event.type === "run_finished") {
      assert.ok(event.ok)
      break
    }
  }
  assert.equal((await basic.state(simple)).messages.at(-1)?.content, expected)
  await waitForSave(basic, simple)
  assert.ok((await basic.clear(simple)).accepted)
  assert.equal((await basic.state(simple)).messages.length, 0)
  await basic.close(simple)
  await delegate(second)
  await mailbox(second)
  await second.close(sid)
  await assert.rejects(() => second.state(sid), { code: "session_unavailable" })
  console.log(JSON.stringify({ http: true, auth: true, seq, chars: stream.length, reconnected: true, cancelled, im: true, question: true, permissions: 2, text_only: true, subagent: true, mailbox: true, context: true }))
}

async function mailbox(client) {
  const {session_id: sid} = await client.open({title: "父子回信"})
  await client.send(sid, "主会话投递验收", "mail")
  const sources = [], completed = [], deliveries = [], answered = []
  for await (const event of client.events(sid)) {
    assert.ok(!["error", "permission_requested", "question_requested"].includes(event.type), JSON.stringify(event))
    if (event.type === "subagent_mail_updated") {
      assert.equal(event.payload.mail.kind, "question")
      assert.equal(event.payload.mail.answered, true)
      answered.push(event.payload.delivery_id)
    }
    if (event.type === "subagent_mail_delivered") {
      const { delivery_id, mail } = event.payload
      assert.ok(delivery_id && mail.body)
      assert.equal(event.session_id, sid)
      assert.equal(event.payload.content, undefined)
      deliveries.push([delivery_id, mail.kind])
    }
    if (event.type === "run_started") sources.push(event.source || "user")
    if (event.type !== "run_finished") continue
    assert.ok(event.ok)
    const snapshot = await client.state(sid)
    const reply = snapshot.messages.at(-1)?.content
    completed.push(event.request_id)
    if (completed.length === 1) {
      assert.match(reply, /主会话已收到进展/)
      await writeFile("data/idle", "yes")
    } else if (completed.length === 2) {
      assert.match(reply, /主会话已收到空闲时的汇报/)
      await writeFile("data/ask", "yes")
    } else if (completed.length === 4) {
      assert.match(reply, /主会话已收到最终结果/)
      assert.deepEqual(sources, ["user", "SubAgentMessage", "SubAgentMessage", "SubAgentFinished"])
      assert.equal(new Set(completed).size, 4)
      assert.equal(snapshot.messages.filter(m => m.role === "user").length, 1)
      assert.deepEqual(deliveries.map(row => row[1]), ["report", "report", "question", "final"])
      assert.equal(new Set(deliveries.map(row => row[0])).size, 4)
      assert.deepEqual(snapshot.subagent_mail.map(item => [item.delivery_id, item.mail.kind]), deliveries)
      assert.ok(snapshot.subagent_mail.every(item => !item.pending && item.before_index <= snapshot.messages.length))
      assert.deepEqual(answered, [deliveries[2][0]])
      assert.equal(snapshot.subagent_mail[2].mail.answered, true)
      assert.deepEqual(snapshot.subagent_mail.map(item => !!item.mail.starts_reply), [false, true, true, true])
      for (const [i, text] of ["主会话已收到进展", "主会话已收到空闲时的汇报", "主会话已回答问题", "主会话已收到最终结果"].entries()) {
        const {before_index} = snapshot.subagent_mail[i]
        const end = snapshot.subagent_mail[i + 1]?.before_index ?? snapshot.messages.length
        assert.ok(snapshot.messages.slice(before_index, end).some(m => m.role === "assistant" && m.content?.includes(text)))
      }
      await writeFile("mail-sid", sid)
      break
    } else {
      assert.match(reply, /主会话已回答问题/)
      await writeFile("data/finish", "yes")
    }
  }
  await waitForSave(client, sid)
  await client.close(sid)
}

async function delegate(client) {
  const {session_id: sid} = await client.open({title: "子代理验收"})
  const {request_id} = await client.send(sid, "验证一次独立的子代理派发", "delegate")
  for await (const event of client.events(sid)) {
    assert.ok(!["error", "permission_requested", "question_requested"].includes(event.type), JSON.stringify(event))
    if (event.type === "run_finished") {
      assert.equal(event.request_id, request_id)
      assert.ok(event.ok)
      break
    }
  }
  const reply = (await client.state(sid)).messages.at(-1)?.content
  assert.match(reply, /main\.py/)
  assert.match(reply, /plugins/)
  assert.match(reply, /这是一个使用 Python 和插件架构的桌面对话项目。/)
  // 已通过 subagent_status 读过完整结果，下一次收件箱处理不得再启动一轮。
  const state = await client.state(sid)
  const late = await client.call("session.events", { session_id: sid, after: state.seq, wait_ms: 1250 })
  assert.equal(state.running, false)
  assert.equal(state.messages.filter(m => m.role === "assistant" && m.content?.includes("main.py")).length, 1)
  assert.equal(late.events.some(e => e.type === "run_started"), false)
  await waitForSave(client, sid)
  await client.close(sid)
}

async function compression(client) {
  const { session_id: sid } = await client.open({ title: "上下文压缩" })
  const events = []
  let after = 0
  for (const text of ["verify-context-history", "接着上一轮聊聊吧"]) {
    const { request_id } = await client.send(sid, text)
    await writeFile("data/changed", "1")
    for await (const event of client.events(sid, after)) {
      after = event.seq
      if (event.type === "context_activity") {
        assert.equal(event.request_id, request_id)
        events.push(event.kind)
        if (event.kind === "running") {
          const state = await client.state(sid)
          assert.equal(state.context_activity.kind, "running")
          assert.equal(state.usage.prompt_tokens, 342189)
          await writeFile("data/running", "1")
        }
      }
      if (event.type === "run_finished") {
        assert.equal(event.ok, true)
        break
      }
      assert.notEqual(event.type, "error", JSON.stringify(event))
    }
  }
  assert.deepEqual(events, ["running", "model"])
  const state = await client.state(sid)
  assert.equal(state.context_activity, null)
  assert.equal(state.usage.from_api, true)
  assert.equal(state.usage.prompt_tokens, 14125)
  assert.ok(state.usage.used_tokens >= 14125 && state.usage.used_tokens < 20000)
  assert.equal(state.usage.budget_tokens, 522500)
  assert.equal(state.usage.compaction.active, true)
  assert.equal(state.usage.compaction.trigger, "window")
  assert.equal(state.messages.at(-1)?.content, "在同一轮中完成了目录检查。")
  const proof = JSON.parse(await readFile("data/proof.json", "utf8"))
  assert.ok(!proof.old && proof.summary && proof.tool)
  await writeFile("context-sid", sid)
  await waitForSave(client, sid)
  await client.close(sid)
}

async function interactive(client) {
  const {session_id: sid} = await client.open({title: "前端交互"})
  const {request_id: rid} = await client.send(sid, "verify-frontend-interaction", "interactive")
  const handled = []
  for await (const event of client.events(sid)) {
    if (event.type === "question_requested") {
      const current = await client.state(sid)
      assert.equal(current.pending.call_id, event.call_id)
      assert.equal(current.pending.question, "选择颜色")
      assert.equal((await client.answer(sid, "old", event.call_id, "stale")).accepted, false)
      assert.equal((await client.answer(sid, rid, event.call_id, "蓝色")).accepted, true)
      assert.equal((await client.answer(sid, rid, event.call_id, "late")).accepted, false)
      handled.push("answered")
    } else if (event.type === "permission_requested") {
      assert.equal(event.name, "read")
      const decision = handled.length === 1 ? "deny" : "allow"
      assert.equal((await client.permission(sid, rid, "old", "allow")).accepted, false)
      assert.equal((await client.permission(sid, rid, event.call_id, decision)).accepted, true)
      assert.equal((await client.permission(sid, rid, event.call_id, "allow")).accepted, false)
      handled.push(decision)
    } else if (event.type === "run_finished") {
      assert.equal(event.ok, true)
      break
    } else {
      assert.notEqual(event.type, "error", JSON.stringify(event))
    }
  }
  assert.deepEqual(handled, ["answered", "deny", "allow"])
  const state = await client.state(sid)
  assert.equal(state.pending, null)
  assert.equal(state.messages.at(-1)?.content, expected)
}

async function resumeViaHttp() {
  const token = randomBytes(32).toString("hex")
  const server = spawn(process.env.PYTHON, ["cli.py", "serve", "--port", "0"], {
    stdio: ["ignore", "pipe", "inherit"],
    env: { ...process.env, DRIFOX_FRONTEND_TOKEN: token },
  })
  const exited = once(server, "exit")
  try {
    const lines = createInterface({ input: server.stdout, crlfDelay: Infinity })
    const { value } = await lines[Symbol.asyncIterator]().next()
    const { url } = JSON.parse(value)
    const client = httpSessionClient(url, token, features)
    await client.handshake()
    const mailSid = await readFile("mail-sid", "utf8").catch(() => "")
    if (mailSid) {
      await client.open({session_id: mailSid})
      const { subagent_mail, messages } = await client.state(mailSid)
      assert.deepEqual(subagent_mail.map(item => item.mail.kind), ["report", "report", "question", "final"])
      assert.equal(subagent_mail[2].mail.answered, true)
      assert.equal(messages.filter(m => m.role === "user").length, 1)
      await client.close(mailSid)
    }
    const sid = await readFile("sid", "utf8")
    const im = await readFile("data/delivered", "utf8")
    const rows = await client.list()
    assert.ok(rows.some(row => row.session_id === sid))
    assert.ok(!rows.some(row => row.session_id === im))
    await assert.rejects(() => client.open({session_id: im}), {code: "session_unavailable"})
    const { seq } = await client.open({session_id: sid})
    const state = await client.state(sid)
    assert.equal(state.messages.filter(m => m.role === "assistant").length, 2)
    const { request_id } = await client.send(sid, "移动端继续", "turn-3")
    for await (const event of client.events(sid, seq)) {
      if (event.type === "run_finished") {
        assert.equal(event.request_id, request_id)
        assert.equal(event.ok, true)
        break
      }
    }
    const replies = (await client.state(sid)).messages.filter(m => m.role === "assistant")
    assert.deepEqual(replies.map(m => m.content), [expected, expected, expected])
    console.log(JSON.stringify({http: true, turns: replies.length}))
  } finally {
    server.kill()
    await exited
  }
}

// 两次启动分别运行在独立 Node 进程中。只把会话 ID、事件位置和已见正文留给下一进程。
async function replaceFrontend(url, phase) {
  const client = httpSessionClient(url, process.env.DRIFOX_FRONTEND_TOKEN, features)
  await client.handshake()
  if (phase === "detach") {
    const config_id = (await client.options()).providers[0].id
    const { session_id, seq } = await client.open({ title: "前端进程退出验收", model: { config_id } })
    // 普通对话验证正文增量。涉及实际操作的请求由运行时先核验交付证据。
    await client.send(session_id, "你好，请讲一个小故事", "detach-turn")
    for await (const event of client.events(session_id, seq)) {
      if (event.type === "stream_chunk" && event.text) {
        assert.ok(event.text.length < expected.length, JSON.stringify(event).slice(0, 400))
        await writeFile("detached.json", JSON.stringify({ session_id, seq: event.seq, text: event.text }))
        console.log(JSON.stringify({ detached: true }))
        return
      }
      assert.ok(!["error", "run_finished", "run_stopped"].includes(event.type), JSON.stringify(event))
    }
    assert.fail("未收到首段正文")
  }
  const { session_id, seq, text } = JSON.parse(await readFile("detached.json", "utf8"))
  await client.open({ session_id })
  let body = text
  for await (const event of client.events(session_id, seq)) {
    assert.ok(!["error", "run_stopped", "snapshot"].includes(event.type), JSON.stringify(event))
    if (event.type === "stream_chunk") body += event.text
    if (event.type === "run_finished") {
      assert.equal(event.request_id, "detach-turn")
      assert.ok(event.ok)
      break
    }
  }
  assert.equal(body, expected)
  await waitForSave(client, session_id)
  assert.equal((await client.state(session_id)).messages.at(-1)?.content, expected)
  await client.close(session_id)
  console.log(JSON.stringify({ replaced_frontend: true }))
}

if (["detach", "resume"].includes(process.argv[3])) await replaceFrontend(process.argv[2], process.argv[3])
else if (process.argv[2] === "stdio") await desktopProcess()
else if (process.argv[2] === "handoff") {
  await desktopProcess()
  await resumeViaHttp()
} else await mobile(process.argv[2])
