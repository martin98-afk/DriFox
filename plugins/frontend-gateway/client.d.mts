/** 独立网关 v1。会话、版本和授权以服务端为准。 */
export type Feature = "question" | "permission"
export type Model = { config_id?: string; model_name?: string; provider_name?: string }
export type Selection = { model?: Model | null; agent?: string }
export type NewSession = Selection & { title?: string; project?: string }
export type Attachment = { type: "text" | "image/png" | "image/jpeg" | "image/webp"; data: string }
type Send = { text: string; request_id?: string; attachments?: Attachment[]; features?: Feature[] }
type Turn = { request_id: string; turn_id: string; text: string }
type ResponseTarget = { request_id: string; call_id: string }
type Decision = "allow" | "deny"
type Version = { expected_seq: number }
type Session = { session_id: string }
type Cursor = Session & { seq: number }
type Receipt = Session & { request_id: string }
type Accepted = { accepted: boolean }
type Changed = Accepted & { seq: number }
type EditResult = { ok: true; message_version: string; draft: string } | { ok: false; error: string }

export type Command =
  | ({ action: "open"; session_id?: string } & NewSession)
  | ({ action: "start" } & NewSession & Send)
  | (Session & (
      | ({ action: "send" } & Send)
      | { action: "stop"; request_id?: string }
      | ({ action: "configure" } & Selection)
      | { action: "clear"; expected_seq?: number }
      | { action: "close" }
      | { action: "rename"; title: string }
      | { action: "move"; project: string }
      | { action: "pin"; pinned: boolean }
      | ({ action: "branch"; count: number; title?: string } & Version)
      | ({ action: "truncate"; count: number } & Version)
      | ({ action: "undo" } & Version)
      | ({ action: "interject" | "withdraw" } & Turn)
      | ({ action: "answer"; answer: string } & ResponseTarget)
      | ({ action: "permission"; decision: Decision; reason?: string } & ResponseTarget)
      | { action: "message_action"; operation: "delete_round" | "rewind_round"; index: number; message_version: string }
    ))

export type StateQuery =
  | { query: "protocol" | "sessions" }
  | { query: "options"; provider?: string }
  | (Session & { query?: "snapshot" })
  | (Session & { query: "status" | "excerpt" })
  | (Session & { query: "chat"; chat_tail?: number; chat_before?: number | null; chat_version?: string })
export type Request = { id: string | number } & (
  | { method: "session.command"; params: Command }
  | { method: "session.state"; params: StateQuery }
  | { method: "session.events"; params: Session & { after?: number; wait_ms?: number } }
)
export type Protocol = { version: 1; commands: Command["action"][]; features: Feature[] }
export type Status = Cursor & { busy: boolean; running: boolean; queued: number; request_id: string }
export type Snapshot = Status & {
  title: string
  project: string
  agent: string
  model_name: string
  config_id: string
  message_count: number
  usage?: { prompt_tokens?: number; used_tokens?: number; from_api?: boolean | null }
  messages: { role: string; content?: unknown; reasoning_content?: string }[]
  stream: { text?: string; reasoning?: string }
  pending: { type: string; call_id?: string } | null
  subagent_mail: { before_index: number }[]
}
export type Options = {
  agents: string[]
  projects: string[]
  providers: { id: string; display_name: string; provider_name: string }[]
  models: { name: string; is_current: boolean }[]
}
export type SessionRow = Session & {
  title: string | null
  project: string | null
  saved_at: number | string | null
  message_count: number | null
}
export type Excerpt = Session & { title: string; content: string; content_type: "text/plain" }
export type ChatPage = Session & { chat_page: true; name: string; message_version: string } & (
  | { messages_unchanged: true }
  | { total: number; offset: number; messages: { role: "user" | "assistant"; index: number; content: string }[] }
)
export type SessionEvent = Cursor & {
  type: string
  ts: number
  request_id?: string
  text?: string
  call_id?: string
  ok?: boolean
}
export type EventBatch = { events: SessionEvent[]; resync: false } | { events: []; resync: true }
export type SnapshotEvent = Cursor & { type: "snapshot"; snapshot: Snapshot }
export type Exchange = (request: Request, signal?: AbortSignal) => Promise<
  { id: Request["id"] } & ({ result: unknown } | { error: { code: string } })
>

export class Sessions {
  constructor(exchange: Exchange, features?: readonly Feature[])
  handshake(): Promise<Protocol>
  list(): Promise<SessionRow[]>
  options(provider?: string): Promise<Options>
  status(id: string, signal?: AbortSignal): Promise<Status>
  excerpt(id: string, signal?: AbortSignal): Promise<Excerpt>
  state(id: string, signal?: AbortSignal): Promise<Snapshot>
  chatPage(id: string, page?: { tail?: number; before?: number | null; version?: string }, signal?: AbortSignal): Promise<ChatPage>
  deleteRound(id: string, index: number, version: string): Promise<EditResult>
  rewindRound(id: string, index: number, version: string): Promise<EditResult>
  open(options?: NewSession & { session_id?: string }): Promise<Cursor>
  start(text: string, requestId?: string, options?: NewSession, attachments?: Attachment[]): Promise<Cursor & Receipt>
  send(id: string, text: string, requestId?: string, attachments?: Attachment[]): Promise<Receipt>
  rename(id: string, title: string): Promise<Changed>
  move(id: string, project: string): Promise<Changed>
  pin(id: string, pinned: boolean): Promise<Changed>
  branch(id: string, count: number, expectedSeq: number, title?: string): Promise<Cursor>
  truncate(id: string, count: number, expectedSeq: number): Promise<Changed>
  undo(id: string, expectedSeq: number): Promise<Changed>
  interject(id: string, requestId: string, turnId: string, text: string): Promise<Accepted>
  withdraw(id: string, requestId: string, turnId: string, text: string): Promise<Accepted>
  configure(id: string, selection: Selection): Promise<Changed>
  clear(id: string): Promise<Changed>
  close(id: string): Promise<Accepted>
  stop(id: string, requestId?: string): Promise<Accepted>
  answer(id: string, requestId: string, callId: string, answer: string): Promise<Accepted>
  permission(id: string, requestId: string, callId: string, decision: Decision, reason?: string): Promise<Accepted>
  events(id: string, after?: number, options?: { signal?: AbortSignal; wait?: number }): AsyncGenerator<SessionEvent | SnapshotEvent, void>
}
export function httpSessionClient(url: string | URL, token: string, features?: readonly Feature[]): Sessions
