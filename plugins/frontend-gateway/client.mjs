/** Electron 主进程、移动端 JS 运行时及独立客户端共用的会话协议。 */
export class Sessions {
  constructor(exchange, features = []) {
    this.exchange = exchange
    this.features = [...features]
    this.sequence = 0
  }

  async call(method, params, signal) {
    const id = ++this.sequence
    const reply = await this.exchange({ id, method, params }, signal)
    if (reply.id !== id) throw new Error("Unexpected response ID")
    if (reply.error) {
      const error = new Error(reply.error.code)
      error.code = reply.error.code
      throw error
    }
    return reply.result
  }

  async handshake() {
    const protocol = await this.call("session.state", { query: "protocol" })
    if (protocol.version !== 1 || !this.features.every(key => protocol.features.includes(key))) {
      throw new Error("Incompatible frontend protocol")
    }
    return protocol
  }

  list() { return this.call("session.state", { query: "sessions" }) }
  options(provider = "") { return this.call("session.state", { query: "options", provider }) }
  status(session_id, signal) { return this.call("session.state", { query: "status", session_id }, signal) }
  excerpt(session_id, signal) { return this.call("session.state", { query: "excerpt", session_id }, signal) }
  state(session_id, signal) { return this.call("session.state", { session_id }, signal) }
  chatPage(session_id, { tail = 60, before = null, version = "" } = {}, signal) {
    return this.call("session.state", { session_id, query: "chat", chat_tail: tail, chat_before: before, chat_version: version }, signal)
  }
  deleteRound(id, index, message_version) { return this.command(id, "message_action", { operation: "delete_round", index, message_version }) }
  rewindRound(id, index, message_version) { return this.command(id, "message_action", { operation: "rewind_round", index, message_version }) }
  open(options = {}) { return this.call("session.command", { ...options, action: "open" }) }
  start(text, request_id = "", options = {}, attachments = []) {
    return this.call("session.command", { ...options, action: "start", text, request_id, features: this.features, attachments })
  }
  command(session_id, action, options = {}) {
    return this.call("session.command", { ...options, session_id, action })
  }

  send(session_id, text, request_id = "", attachments = []) {
    const params = { text, request_id, features: this.features }
    if (attachments.length) params.attachments = attachments
    return this.command(session_id, "send", params)
  }

  rename(id, title) { return this.command(id, "rename", { title }) }
  move(id, project) { return this.command(id, "move", { project }) }
  pin(id, pinned) { return this.command(id, "pin", { pinned }) }
  branch(id, count, expected_seq, title) { return this.command(id, "branch", { count, expected_seq, title }) }
  truncate(id, count, expected_seq) { return this.command(id, "truncate", { count, expected_seq }) }
  undo(id, expected_seq) { return this.command(id, "undo", { expected_seq }) }
  interject(id, request_id, turn_id, text) { return this.command(id, "interject", { request_id, turn_id, text }) }
  withdraw(id, request_id, turn_id, text) { return this.command(id, "withdraw", { request_id, turn_id, text }) }

  configure(session_id, selection) { return this.command(session_id, "configure", selection) }
  clear(session_id) { return this.command(session_id, "clear") }
  close(session_id) { return this.command(session_id, "close") }
  stop(session_id, request_id = "") { return this.command(session_id, "stop", { request_id }) }
  answer(session_id, request_id, call_id, answer) {
    return this.command(session_id, "answer", { request_id, call_id, answer })
  }
  permission(session_id, request_id, call_id, decision, reason = "") {
    return this.command(session_id, "permission", { request_id, call_id, decision, reason })
  }

  // 先读快照取得 seq。离线过久丢失事件时，调用方用 snapshot 原子替换当前视图。
  async *events(session_id, after = 0, { signal, wait = 10000 } = {}) {
    while (!signal?.aborted) {
      const batch = await this.call("session.events", { session_id, after, wait_ms: wait }, signal)
      const fresh = batch.events.filter(event => event.seq > after)
      if (batch.resync || fresh.some((event, i) => event.seq !== after + i + 1 || event.session_id !== session_id)) {
        const snapshot = await this.state(session_id, signal)
        after = snapshot.seq
        yield { type: "snapshot", session_id, seq: after, snapshot }
        continue
      }
      for (const event of fresh) {
        if (signal?.aborted) return
        after = event.seq
        yield event
      }
    }
  }
}

export function httpSessionClient(url, token, features) {
  const target = new URL(url)
  if (target.protocol !== "https:" &&
      !(target.protocol === "http:" && ["localhost", "127.0.0.1", "[::1]"].includes(target.hostname))) {
    throw new Error("Remote frontends require HTTPS")
  }
  if (!token || target.username || target.password) throw new Error("Provide an access token outside the URL")
  return new Sessions(async (request, signal) => {
    const response = await fetch(url, {
      method: "POST",
      redirect: "error",
      headers: { "Content-Type": "application/json", Authorization: "Bearer " + token },
      body: JSON.stringify(request),
      signal,
    })
    if (!response.ok) throw new Error("Frontend HTTP " + response.status)
    return response.json()
  }, features)
}
