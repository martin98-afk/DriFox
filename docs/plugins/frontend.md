# 从其它前端接入 DriFox 会话

接入对话、工具调用和历史记录时，客户端只需要三个能力。`session.command` 执行命令，`session.state` 读取状态，`session.events` 订阅增量。后端保存模型配置、工具执行状态和原始会话。桌面客户端可以继续使用 Qt 的窗口、主题和布局，独立客户端可按自己的界面渲染这些数据。

## 前端与后端的进程边界

需要在关闭或替换前端后继续生成时，让独立进程运行 `cli.py serve --port 0`，由该进程加载服务插件和 `frontend-gateway`。在所有可信客户端中复用同一个服务地址和令牌。旧客户端退出时停止订阅即可，不要调用 `stop` 或 `close`。新客户端重新握手，用同一 `session_id` 打开会话，按上次已消费的 `seq` 补读事件。如果收到 `snapshot`，用它替换旧视图。已确认的消息不要重复发送。

`--stdio` 适合由一个客户端管理的子进程。标准输入关闭时服务也会退出。Qt 桌面默认由 Zero 启动一个随桌面退出的独立执行进程。多个窗口共享这个进程，按作用域绑定会话与订阅。桌面内部使用私有双向套接字，与网关的 stdio 协议分开。单独运行 `serve` 会创建独立的后端实例，不能接管另一个进程内尚未落库的生成任务。请勿让多个后端同时写同一会话。

`session.state` 的 `excerpt` 查询可为独立前端生成已打开会话的当前纯文本摘录。它沿用上下文服务的长度限制和内容过滤规则，保留工具摘要，过滤系统消息、Hook、推理和工具结果。已发消息引用应优先显示该轮保存的快照，不能用当前摘录替代历史快照。该查询不提供历史快照，也不授予额外的历史访问权。

## 桌面会话镜像

每个窗口通过会话服务持有当前会话的本地视图。无参数的 `get_current_session()` 只在缺少初始快照时取数。后端维护该窗口的投影版本，按变化发送字段、消息尾段和缓存统计。客户端忽略已应用的版本，遇到版本跳跃或会话不匹配时重新取快照。列表查询不能回写当前会话。切换时，命令回执携带视图变化，队列里较早的通知不会把窗口切回去。

前台流式片段、结束和错误通知在产生时记录所选会话和版本。窗口切换后，即使很快切回同一个会话，也只接收本次选中之后的前台通知。带有独立会话标识的后台事件继续投递。切走后，连接释放普通历史的正文比对副本，并用弱引用复用界面仍在使用的会话。临时会话、待置顶草稿和待发送的技能或命令仍由窗口保留。

常规发送先展示提问和助手占位，再异步提交。回执按原轮次和卡片核对，失败时保留新草稿。运行时的完整消息先合并到后端会话，再通知界面。正文与推理片段分开短暂聚合，控制事件到达前先交付此前内容。桌面内部的版本只对当前连接有效，独立网关仍使用自己的事件游标。

命令和技能提示随本次发送请求排队。取消排队时一并丢弃，下一轮不会继承。预处理失败时，后端先解除本轮忙碌状态，再通知客户端具体原因。

非临时会话使用消息日志时，后端在提问入列时保存提问，在插话入队时预写带 `_interject_pending` 的用户消息。插话尚未消费时，撤回只删除对应会话和轮次的预写消息。入队和撤回保留本轮已有的流式片段。模型请求准备或重试等待期间遇到插话，运行时先接收新输入，再用更新后的上下文请求模型。主动停止仍会终止请求。

日志追加的是版本变化，版本可以包含删除。普通窗口保存只提交保存意图，正文由后端读取。截断、撤销、分支使用显式命令。后端的同步保存、清空和删除会使已排队的旧快照失效。

打开历史时，后台读取会话并准备显示索引。存储端最多暂存最近一次打开的快照，凭据有效期为 15 秒，只能使用一次。会话、版本或流式状态发生变化时，恢复操作重新读取后端记录。前端收到独立副本，不能通过修改展示内容覆盖原始记录。

草稿创建时已有会话 ID，手动改名要区分草稿和已保存记录。标题最多 512 个字符，写库前先校验长度。首次保存保留手动标题，延迟生成的自动标题不能覆盖它。空团队成员的模型选择由后端更新已有记录，不能因此创建空历史。旧格式空记录若带有元数据、团队标识、置顶或手动标题，维护清理会保留它们。

置顶草稿首次发送时，窗口把置顶意图随请求交给后端。即使马上切到其他会话，后端也能在首次创建历史记录时应用置顶。后续保存保留用户手动调整的状态。

流式回复时，Qt 页脚的波形按 2.1 秒一个周期绘制 42 帧，避免高刷新率屏幕重复重绘透明父控件。这个频率只影响页脚动效，正文接收和显示保持原有节奏。启用减少动效后波形保持静止。

## 在 Qt 中接续当前对话

独立前端默认使用自己的会话。要把正在生成的原会话呈现在另一套界面里，另外声明高权限的 `session.active`，仅限 Qt 主线程。可用[整窗插件入口](desktop-studio.md#让模型自己试运行和修复)自动路由。也可在已授权的 UI 回调中直接调用。

```python
active = pool["session.active"]
snap = active("open")
sid = snap["session_id"]
unsubscribe = active("events", session_id=sid, callback=refresh)
snap = active("state", session_id=sid)
```

- `open` 只读当前会话。事件仅携带 `session_id`、`type`、`seq`，收到后合并刷新快照。显示 `messages` 和 `stream.text`，不要重发原请求。
- `draft` 用 `expected` 对照旧文字后写入 `text`，冲突时保留两个版本。原窗口管理附件，快照只提供附件数。普通文本 `send` 保留原输入框内容和附件，检查返回的 `accepted`。普通 Qt 前端默认将授权交互交给原窗口处理。Web 模板默认在网页内确认。申请 `session.approval` 后也可以自绘确认和提问，沿用原会话审批策略。
- `stop` 需要会话 ID 和该轮的 `request_id`。过期请求会返回 `accepted=False`；定向停止不取消其他已接受的排队请求，全会话停止仍撤销全部排队消息。退出时取消订阅即可，无需停止生成或关闭原会话。切换活动会话后不再接受旧 ID 的操作。

使用 `register_chat_frontend` 时，`attach=True` 配合 `session.active` 接续原会话。调用 `api.command("send", session_id=api.current, text=正文, with_attachments=True)` 会打开桌面选取框，待用户选好文件后再次核对当前会话。取消时返回 `accepted=False`，不挪用原输入框的附件。不要在视图初始化时触发选取。原会话等待用户答题、批准操作或切换了会话时，挂载层会把控制权交回桌面。需要自行检测的插件可查询 `active("attention", session_id=sid)`。

需要用户历史时声明 `session.library` 并传 `history=True`，在首次打开会话前连接，随后用 `api.state(query="sessions")` 列出可用会话。需要团队概况时声明 `team.read` 并传 `teams=True`，使用 `api.state(query="teams")` 获取当前团队运行标识和标签。两项均需显式启用和相应授权。私人会话的提问和审批由独立前端按会话协议处理。

## 桌面插件操作

在 DriFox 内运行的插件可以[自制整套桌面](desktop-studio.md#自制整套桌面)。Qt 使用 `api.desktop` 和 `api.panel`，Web 使用 `drifox.call` 和 `drifox.mount`。这些本机界面操作只通过插件声明的能力注入，不随下面的网络会话协议发布。

Qt 自绘确认时，在清单和 `features` 中加入 `session.approval`。收到会话事件后用 `api.state(sid, query="pending")` 读取当前问题或工具申请。用户确认后，审批通过 `api.command("permission", session_id=sid, request_id=rid, call_id=cid, decision="allow")`，拒绝用 `decision="deny", reason=原因`。提问用 `api.command("answer", session_id=sid, request_id=rid, call_id=cid, answer=回答)`。使用原请求标识，过期后重新读状态。不得根据页面内容或模型输出自动批准。

## 启动后端

以下命令使用独立的虚拟环境，保留已有桌面环境。Windows 对应的解释器路径为 `.venv-server\Scripts\python.exe`。

```bash
UV_PROJECT_ENVIRONMENT=.venv-server uv sync --locked --no-default-groups
.venv-server/bin/python cli.py serve
```

`serve` 启动会话服务和配置中已启用的 IM。默认没有外部会话端口。按 Ctrl+C 正常退出。启用了真实 IM 账号时，应由一个进程持有连接，避免多进程重复接收。换进程继续同一个会话时，先让前一个进程完成保存并退出。多客户端同时使用时，可以连接同一个 HTTP 后端。

| 方式 | 启动参数 | 用途 |
| --- | --- | --- |
| 标准输入输出 | `serve --stdio` | 由 Electron 主进程或本机客户端创建子进程，通过私有管道交换逐行 JSON |
| HTTP | `serve --port 0` | 监听 `127.0.0.1` 上的随机端口，也可指定固定端口。第一行就绪消息的 `url` 是完整的 `/v1` 地址 |
| 进程内 | 通过插件声明上述三项能力 | 用能力池直接调用，参照 [frontend-gateway 的服务入口](../../plugins/frontend-gateway/services/__init__.py) |

HTTP 模式从环境变量 `DRIFOX_FRONTEND_TOKEN` 读取随机令牌，至少 32 个可打印 ASCII 字符且不含空格。令牌由启动方生成并安全交给客户端。请求使用 `Authorization: Bearer <token>` 和 `Content-Type: application/json`。只接受 `POST /v1`，请求体上限为 1 MiB，带 `Origin` 的请求会被拒绝。移动设备应通过受保护的隧道或有访问控制的 HTTPS 代理接入。远程客户端库拒绝明文 HTTP。

令牌持有者可读取该网关有权访问的历史、发送消息并响应工具审批。不要把它放进 URL、网页脚本、渲染进程或日志。客户端只传模型选择标识。消息和工具结果仍可能包含敏感内容，按私人会话处理。网关面向同一个用户的可信客户端，不提供多租户隔离。

## Electron 主进程示例

在仓库根目录创建一个 `.mjs` 文件。下面的例子使用已经配置好的默认模型，读取流并在终态后退出。生产客户端要把允许的操作逐个映射到渲染进程的 IPC 接口。

```js
import { spawn } from "node:child_process"
import { randomUUID } from "node:crypto"
import { connectProcess } from "./plugins/frontend-gateway/stdio.mjs"

const child = spawn(".venv-server/bin/python", ["cli.py", "serve", "--stdio"], {
  stdio: ["pipe", "pipe", "inherit"]
})
try {
  const client = await connectProcess(child, [])
  await client.handshake()
  const { session_id: sid } = await client.open({ title: "从新前端开始" })
  const { seq } = await client.state(sid)
  const { request_id } = await client.send(sid, "你好", randomUUID())
  for await (const event of client.events(sid, seq)) {
    if (event.type === "snapshot") {
      console.log(event.snapshot.messages, event.snapshot.stream)
      if (!event.snapshot.running && !event.snapshot.queued) break
      continue
    }
    if (event.request_id !== request_id) continue
    if (event.type === "stream_chunk") process.stdout.write(event.text)
    if (event.type === "error") console.error(event.message)
    if (event.type === "run_finished" || event.type === "run_stopped") break
  }
  console.log((await client.state(sid)).usage)
} finally {
  child.stdin.end()
}
```

移动端有 `fetch`、`URL` 和异步迭代器时，可直接复用 [client.mjs](../../plugins/frontend-gateway/client.mjs)。从安全存储取得 `url` 和 `token` 后，以下代码列出可用会话。要继续某个会话，用 `client.open({ session_id })`，再读取快照和订阅事件。

```js
import { httpSessionClient } from "./plugins/frontend-gateway/client.mjs"

export async function connect(url, token) {
  const client = httpSessionClient(url, token, [])
  await client.handshake()
  return { client, sessions: await client.list() }
}
```

## 会话协议 v1

管道每行一个 JSON 对象，HTTP 每次请求一个对象。`id` 用于配对请求和返回，`request_id` 用于追踪一次生成。两者各自独立。握手示例为

```json
{"id":1,"method":"session.state","params":{"query":"protocol"}}
```

成功时读取 `result`，失败时读取 `error.code`。网关只转发下表对应的三个方法。`session.library` 由受信任的进程内插件按需申请，外部请求不能自行扩权。

| JS 客户端 | 协议和用途 |
| --- | --- |
| `handshake()` | `session.state` 的 `protocol` 查询，返回版本、命令和可选交互能力 |
| `options(provider)` | `session.state` 的 `options` 查询，返回服务商、模型、项目和主智能体列表 |
| `list()` | `session.state` 的 `sessions` 查询，返回可见的历史会话 |
| `open({title, project, agent, model})` | `session.command` 的 `open` 操作，创建会话。传入 `{session_id}` 可恢复已有会话。返回 `session_id` 和 `seq` |
| `state(sid)` | `session.state` 的 `snapshot` 查询。返回消息、在途的 `stream`、交互请求 `pending`、`usage`、`context_activity`、运行状态和 `seq` |
| `excerpt(sid)` | `session.state` 的 `excerpt` 查询，返回 `session_id`、`title`、`content_type` 和 `content`。需先打开该会话 |
| `status(sid)` | `session.state` 的 `status` 查询，只返回 `session_id`、`seq`、`request_id`、`running`、`queued`、`busy` |
| `send(sid, text, requestId, attachments)` | `session.command` 的 `send`，返回本次的 `request_id`。重试沿用原 ID、正文、附件和交互能力 |
| `rename(sid, title)`、`move(sid, project)`、`pin(sid, pinned)` | 修改标题、移动到已有项目、设置置顶。只操作本作用域已经打开的会话 |
| `branch(sid, count, seq, title)` | 复制快照里前 `count` 条可见消息，返回独立的 `session_id` 和游标。源会话保持不变 |
| `truncate(sid, count, seq)`、`undo(sid, seq)` | 截断时保留前 `count` 条可见消息。撤销时传截断回执的 `seq`，只恢复本次连接内最近一次仍有效的截断。最多保留 8 个会话的撤销记录 |
| `interject(sid, requestId, turnId, text)`、`withdraw(sid, requestId, turnId, text)` | 插话与撤回共用同一个独立的 `turnId`。只接受当前正在运行且没有待处理交互的请求，已消费的插话不能撤回 |
| `events(sid, seq)` | `session.events` 按 `after` 游标读增量，`wait_ms` 可取 0 至 25,000。客户端支持通过 `AbortSignal` 结束监听 |
| `stop(sid, requestId)` | 取消指定请求。只停止事件监听不会取消生成 |
| `answer(sid, requestId, callId, text)` | 回答 `question_requested`。请使用事件中的请求和调用 ID |
| `permission(sid, requestId, callId, decision, reason)` | 响应 `permission_requested`。决定只接受 `allow` 或 `deny`。过期或重复响应返回 `accepted: false` |
| `configure(sid, {model, agent})` | 切换模型或主智能体。`model` 只接受 `config_id`、`model_name`、`provider_name` 这些选择标识 |
| `clear(sid)` | 清空该会话的消息和压缩状态，操作前应向用户确认 |
| `close(sid)` | 解除该会话的运行时绑定和事件订阅，保留历史。共享网关上其它客户端也需要重新打开它 |

`attachments` 可省略。每个元素仅包含 `type` 与 `data`。`text` 使用正文，`image/png`、`image/jpeg`、`image/webp` 使用 Base64，图片需要支持视觉的模型。最多 8 项，编码后合计最多 8 MiB，还受传输层请求大小限制。不能传本地文件路径要求后端代读。

调用新增命令前先检查 `handshake().commands`。分支、截断和撤销的原始参数名为 `expected_seq`。收到 `session_changed` 后重新读取快照。版本过期时刷新并由用户重新选择操作位置，避免把删除操作自动重放到另一轮。公开接口不接受原始 Hook、任意元数据或消息列表替换。

### 客户端的处理顺序

1. 先协商能力。示例用空数组表示纯文本客户端。只有已做好提问和审批交互的客户端才声明 `["question", "permission"]`。缺少提问能力时，模型拿不到提问工具。需要交互审批时，缺少审批能力不能自动同意。
2. 打开会话后读取快照，从 `snapshot.seq` 之后开始消费事件。重连时先恢复 `stream.text`、`stream.reasoning` 和 `pending`。`stream_chunk` 和 `reasoning` 的增量均在 `text` 字段。正在生成的消息结束后，以最新快照为准。
3. 单会话的事件缓存最多保留 1,024 条和 2 MiB。游标失效时服务端返回 `resync: true`。客户端库会发出 `type: "snapshot"` 事件，用其中的 `snapshot` 整体替换本地视图，避免重复拼接内容。跨进程重启后重新打开并读取状态。
4. 收到 `subagent_mail_delivered` 后，按会话和 `payload.delivery_id` 去重。用 `payload.mail.kind` 区分进展、提问和最终结果，引用不增加用户发言轮次。
   - `payload.pending` 为真表示来信仍在排队。等 `messages_updated` 后读取 `client.state(sid)`，避免把来信提前挂到前一个工具或回复上。
   - 按快照中 `subagent_mail` 的顺序插入引用。`before_index` 表示该引用之前的 `messages` 条数，工具消息也计入。相同位置有多封信时保持数组顺序。`mail.starts_reply` 为真时，在新回复的开头显示这封信，否则在当前回复中就地插入。
   - 收到 `subagent_mail_updated` 时，按投递 ID 更新原引用。`mail.answered` 为真即可显示「已回复」。切换会话或重连时直接从快照恢复位置与状态，避免再次追加。
5. 用 `context_updated` 确认本次输入计量，用 `context_activity` 展示正在压缩和最终采用的摘要方式。压缩只改变模型请求，历史记录仍保留原文。详见[压缩线与有效窗口](runtime-engines.md)。
6. 收到 `run_finished` 或 `run_stopped` 后，最后一次保存可能仍在进行。修改配置、清空或关闭之前可查 `(await client.status(sid)).busy`。收到 `session_busy` 时再检查状态，避免旧操作误改新一轮。历史不可用会返回 `session_unavailable`。
7. 同一个网关运行期只保留最近 1,024 条发送回执。相同会话内复用请求 ID 但改变内容或能力会被拒绝。重启进程或超过保留范围后，要先对照历史再决定是否重发。

### 本机团队会话与来信

普通输入区的「团队」与成员输入区的「离开团队」由 `system-team` 插件注册。Qt 适配层通过 `team.session` 提供 `describe`、`start`、`back` 和 `leave`。打开面板时保存当前会话、模板成员或团队快照，确认时重新核对。草稿和附件在队长会话绑定成功后才转移。团队工作时可先返回发起会话或新建普通对话。输入区用 `team.read.get_team_progress` 按任务版本刷新计数，隐藏时停止刷新。任务详情和消息泳道仍在顶部任务板。

团队成员各自拥有会话。会话消息中的 `_team_mail` 信封保存邮件编号、收发会话 ID 和两端的团队运行 ID。任务邮件还带有任务编号和指派、汇报标记，折叠时预览真实内容。空闲时，成员来信开启一轮新对话。运行时插入的来信跟随实际读取顺序出现在工具步骤间，不增加一轮用户发言。展示投影与路由字段不会加入模型的工具参数。

来信巡检、领取及重试由执行进程中的工具域团队服务维护，每个执行进程共享一个消费者，最后一个会话客户端退出后清理。模型域只经内部 `service.tool_service:team_mail_inject` 注入正在运行的收件会话；会话域经内部 `service.tool_service:team_delivery` 持有租约并读取团队展示/管理快照。两项均不属于 UI、工具插件或独立前端 API。`system-team` 仍是可选的 UI 和组队工具插件，禁用其表现层不使已持久化的团队邮件失去执行端归属。当前 Worker 输出结构化 `presentation`，旧版 Worker 兼容投影只留在可选插件。

本机界面通过 `team.member.open` 打开发件人的会话。调用时传入完整的发件会话 ID、`expected_session_id`（收件会话）和 `run_id`（发件团队）。跨团队或有一方已离队时还需传入 `mail_id`，宿主会核对当前会话中这封信的收发身份。仅有历史短标签的来信要在同一活动团队内唯一匹配后才能跳转。发起者可通过团队抽屉返回原会话。

离队时同步保存当前脏会话，清空团队身份与成员快照。占位标题会换成成员短标识加任务名，用户命名和已有的会话标题保持不变。会话元数据里的 `past_team_runs` 只记录过往运行 ID，供旧来信校验。只有原始信封、收件会话及发件会话的运行归属都能核实时才打开历史，跳转不恢复团队、Leader 权限或旧任务。早期版本退出时未保留归属的历史不根据标题猜测目标。

团队任务来信触发的模型请求失败后，未完成的邮件退回待处理，界面显示重试入口，不自动反复发起请求。只有最后一轮尚未答复、邮件编号和收发身份一致时才复用该轮。草稿和附件保留，已有工具步骤或正文的轮次不会被覆盖。`tools/verify_zero_reload.py --team` 验证这条路径，`--team-mail` 验证切换成员、收信、热重载与重启。

Qt 中，团队和子代理插件都通过 SDK 的 `render_agent_quote` 渲染引用。审批申请在展示时只使用结构化工具信息，折叠时保留工具和目标文件。成员的工具确认由团队内部处理，前端无需代答。普通会话和 Leader 自己的工具确认沿用原交互流程。

## 本机插件如何替换界面

分发根内的受信任插件可以用 `system_services.modes` 选择启动模式，用 `implements` 为某个角色声明实现。使用方在 `uses` 声明需要的角色，调用 `drifox_zero.application.optional` 按角色解析。一个启动模式下，同一角色有两个提供者时会拒绝启动。详见[独立角色测试](../../tests/plugins/test_frontend_contract.py)。

会话入口没有对桌面窗口的要求。需要沿用桌面扩展时，按实际功能提供对应的角色，如 `frontend.identity`、`frontend.appearance`、`frontend.process_confirmation`。Qt 控件扩展仍需在新前端实现对应的界面。缺少需要人工确认的能力时，不授予额外的进程权限。

普通插件默认只可访问自身创建的前端会话。网关在获得 `session.library` 后可列出并继续普通桌面会话。临时、归档、团队运行以及其它路由拥有的会话不会因此开放。IM 通过 `session.background` 按平台和会话分隔。

## 验证接入

`.venv/bin/python -m pytest -q tests/plugins/test_session_protocol_process.py tests/plugins/test_frontend_contract.py` 会运行无 Qt 前端与独立后端、Node.js 管道与 HTTP 客户端。前者使用本机模型暂停点，分别检查首问、流式片段和最终回复，验证前端进程不打开 SQLite。

在仓库根运行以下命令。需要已安装 Node.js 和桌面开发环境。测试用独立数据目录、本地流式模型和回环 IM，不使用真实账号。

```bash
.venv/bin/python -m tools.verify_headless --python .venv-server/bin/python
.venv/bin/python -m tools.verify_headless --python .venv-server/bin/python --desktop-source
.venv/bin/python tools/verify_zero_reload.py --handoff --backend-python .venv-server/bin/python --artifacts /tmp/drifox-handoff
.venv/bin/python tools/verify_zero_reload.py --context --artifacts /tmp/drifox-context
.venv/bin/python tools/verify_zero_reload.py --mailbox --artifacts /tmp/drifox-mailbox
.venv/bin/python tools/verify_zero_reload.py --team-mail --artifacts /tmp/drifox-team-mail
.venv/bin/python tools/verify_zero_reload.py --team --artifacts /tmp/drifox-team
```

`--team-mail` 实际点击引用，检查来信位置、切换时交错收信、双向跳转、草稿、热重载与重启恢复。`--team` 验证建团、成员增减、任务依赖和转派、通信和看板、并发审批、首字前切回 Leader、展开申请并跳转到对应成员、后台文件写入、模板、跨团队跳转、交接和解散。

前两项分别移除和保留 Qt 插件源码，检查运行过程中没有导入 Qt。`--handoff` 验证同一会话从 Qt 交给标准输入输出客户端，再交给 HTTP 客户端，最后回到 Qt。`--context` 在同一轮中修改上下文长度与压缩比例，检查实际续请求中的摘要、工具结果和桌面用量。`--mailbox` 检查并发收信、工具间的位置、切换会话、界面热重载、任务收尾后的服务更新、两轮任务的显示与进程重启后的历史恢复。完整客户端示例见[跨进程验收脚本](../../tests/fixtures/frontend_client.mjs)。



### 统一聊天投影与普通用户轮次操作

独立前端可使用 `session.state`（`query="chat"`，参数 `chat_tail`、`chat_before`、`chat_version`）
获取与手机端一致的可见聊天分页。已打开会话的普通用户轮次由 `session.command`
的 `message_action` 处理（`operation="delete_round"` 或 `"rewind_round"`，
`index` 与 `message_version` 来自分页）。后端负责归属、版本、忙碌状态和范围检查；
不执行文件回滚。旧的 `truncate` / `undo` 仍是独立的可撤销截断语义。

新会话首问可以使用 `session.command(action="start", text=..., request_id=...)`；同一前端作用域内同一请求 ID 不重复创建会话。空首问不创建历史，订阅如错过前缀应重新获取快照。
