/** 在独立 JavaScript 进程中运行。此客户端不依赖 Python 包或桌面组件。 */
import assert from "node:assert/strict"
import { spawn } from "node:child_process"
import { once } from "node:events"
import { readFile, writeFile } from "node:fs/promises"
import { setTimeout as delay } from "node:timers/promises"
import { httpSessionClient } from "../../plugins/frontend-gateway/client.mjs"
import { connectProcess } from "../../plugins/frontend-gateway/stdio.mjs"

const expected = await readFile("expected.txt", "utf8")
const features = ["question", "permission"]

async function desktopProcess() {
  const child = spawn(process.env.PYTHON, ["cli.py", "serve", "--stdio"], { stdio: ["pipe", "pipe", "inherit"] })
  const exited = once(child, "exit")
  try {
    const client = await connectProcess(child, features)
    assert.equal((await client.handshake()).version, 1)
    const sid = await readFile("sid", "utf8")
    const rows = await client.list()
    assert.equal(rows.some(row => row.session_id === sid), true, JSON.stringify(rows))
    const { session_id } = await client.open({ session_id: sid })
    assert.equal(session_id, sid)
    const resumed = await client.state(sid)
    assert.equal(resumed.messages.at(-1)?.content, expected)
    assert.equal(resumed.running, false)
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
  assert.notEqual(sid, other)
  await assert.rejects(() => client.state("missing"), { code: "session_unavailable" })
  await assert.rejects(() => client.open({ session_id: "missing" }), { code: "session_unavailable" })
  const first = await client.state(sid)
  assert.equal(first.running, false)
  const receipt = await client.send(sid, "测试独立前端", "turn-1")
  assert.deepEqual(await client.send(sid, "测试独立前端", "turn-1"), receipt)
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
  await second.command(sid, "close")
  await assert.rejects(() => second.state(sid), { code: "session_unavailable" })
  console.log(JSON.stringify({ http: true, auth: true, seq, chars: stream.length, reconnected: true, cancelled, im: true }))
}

if (process.argv[2] === "stdio") await desktopProcess()
else await mobile(process.argv[2])
