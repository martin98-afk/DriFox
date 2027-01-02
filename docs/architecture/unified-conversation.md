# 统一会话架构（Unified Conversation）

> 运行模型为单一对话视图和多个并行会话。第 6 节记录当前生命周期约定。
> 目标：对话前端只有一套、后端统一服务处理并行会话、活动状态驱动侧栏、资源由服务端集中管控。
> 参考：DeepSeek Harness（dsh）的 Host `sessionController` + 投影/订阅模型；HanaAgent 的单主进程 + 渲染层切换会话。

> **现状（2027-01-03）**：统一会话架构已落地，代码位于 `plugins/session_backend/core/conversation/`
> （`ChatBackend` / `ConversationService` / `SessionRunner` / `SessionRuntime`），事件词汇与 `ActivityTable`
> 位于 `plugins/session_events/`，Qt 视图与 Mixin 位于 `plugins/qt_frontend/`。
> 下列路径已更新为当前位置；完整现状见 [`current-architecture.md`](./current-architecture.md)。

## 1. 迁移前的结构与问题

- 一个标签页 = 一个 `OpenAIChatToolWindow`（`plugins/qt_frontend/main_widget.py`，约 2.6 万行）= 一整套前端控件 + 一整套后端：
  `ChatBackend`（每窗一个）里各自持有 `SessionManager`、`HookManager`、`QThreadPool`、`ChatEngine`、`ToolExecutor`、`SubAgentManager` 等。
- 后果：会话越多内存线性上涨；切换会话靠切窗口（`TabManagerWindow._windows`）；并行对话不受控；
  状态散落在窗口字段（`_activity_session`、`_theme_needs_refresh`…）；侧栏 = 已打开的标签页。
- 新会话模型是「会话树」：会话属于项目、可 fork/分支/派生子代理会话。UI 不再以「打开了哪些标签页」组织。

## 2. 目标结构

```
前端（单套）
  MainWindow 壳（标题栏 / 侧栏 / 工作台 / 对话区）
    ├─ ActivityStrip      侧栏折叠条：活动会话（样式沿用 TabItem，数据源=ActivityTable）
    ├─ ConversationView   唯一对话视图：消息区 + 输入区 + 状态条，一次绑定一个 session_id
    └─ Workbench / 浮动卡 / 插件窗口
        │  订阅(session_id) / 命令(session_id, …)
后端（统一服务，进程单例）
  ConversationService
    ├─ runtimes: session_id → SessionRuntime（状态机 + run + 消息体 + 订阅者）
    ├─ ActivityTable  活动表（活动条与历史页角标的唯一状态源）
    ├─ 共享重组件：HookManager / ToolExecutor / AgentManager / MemoryManager / 引擎工厂 / 线程池
    ├─ 存储：SessionStore / HistoryManager / SessionRepository（DB 回源）
    └─ 事件分发：per-session 事件（带 seq）
```

## 3. 不变量（实现与评审必须满足）

1. `ConversationService` 进程内唯一。所有 API 以 `session_id` 寻址，不接受「当前窗口/当前会话」的隐式上下文。
2. `ConversationView` 一次只绑定一个 `session_id`。切换 = 退订旧会话 → 取快照 → 订阅新会话。
3. 一个会话同一时刻最多一个活跃 run；不同会话可并行 run。
4. 会话运行状态的权威只在服务端 `ActivityTable`，前端只做投影，不自存状态。
5. 活动会话 = `running` | `waiting_answer` | `error`。`finished` / `stopped` 立即移出（默认不显示）。
6. 资源所有权在服务端：订阅者、排队请求与 run 都是运行时引用；无引用 → 冷却 → 超时释放重对象（消息体从 DB 重载）。
7. 事件带 `seq`：先快照后增量；发现 seq 缺口用快照重同步。
8. UI 层不直接持有会话运行时对象；只持有订阅句柄和快照数据。
9. 普通新会话默认使用用户最后手动选择的服务商和模型。打开历史会话只恢复该会话的模型，不改变新会话默认值。分支和上下文交接沿用来源会话的模型。

## 4. 会话状态机

| 状态 | 进入 | 退出 |
|---|---|---|
| `running` | `send()` 接受；`stream_started`；`question_answered` / 权限决定后恢复 | → `waiting_answer` / `error` / 完成 |
| `waiting_answer` | `permission_requested`；提问（question）事件 | → `running`（回答/决定）；→ 完成/停止 |
| `error` | `error_occurred` / run 失败 | `dismiss_error()`（用户打开该会话确认）、新 `send()` 成功、删除会话 |
| 移出活动表 | `stream_finished`（成功）、`stop()`/取消完成、删除会话 | — |

`ActivityRow`：`session_id, title, state, project, updated_at, request_id, error`。

## 5. 事件与订阅

- 事件类型对齐现有 ChatBackend 信号名：`stream_started / stream_chunk / reasoning_content /
  tool_call_started / tool_result_received / permission_requested / question_requested /
  error_occurred / stream_finished / messages_updated / context_updated`，外加 `activity_changed`。
- `ConversationService.session_event(session_id, event)`：只投递给该会话的订阅者。
- `ConversationService.activity_changed(row, removed)`：轻量投递活动表的增量（活动条/历史页角标）。
- 线程模型：worker 线程产生事件 → 服务层汇总 → Qt 信号投递到主线程（接收方只读快照/事件 dict）。
- 提问选项、工具参数等事件数据在发布者、各订阅者与会话快照之间独立传递。内置字典、列表、元组按内容复制，插件自有对象仍由插件管理。重入发布时，修改返回的事件也不会改写待投递的数据。
- 仅编辑排队消息时保留执行权。撤回、取消、清空队列或收到终态时，释放对应请求的独占状态，其他会话可以继续派发。

## 6. 资源管控

| 项 | 策略 |
|---|---|
| 并行 run 上限 | `max_parallel_runs`（可配置，默认 32：最大支持 32 并发对话）；超额 send 进入队列，run 腾出后自动 dispatched |
| 运行时驻留 | 有引用（订阅者 / 活跃 run / 已排队请求）保活；无引用进入冷却，`idle_ttl_s` 到期自动 `release_runtime` |
| 驻留上限 | `max_runtimes`（默认 32）；超额驱逐最久未用的无引用 runtime |
| 会话缓存 | `DEFAULT_MAX_CACHED_SESSIONS = 32`（对齐最大并发）；运行中或已排队的会话由 pin 谓词保护，不淘汰、不释放消息体 |
| 消息体 | 未绑定且没有运行或排队请求的会话可释放（`release_messages`），需要时从 DB 重载（已有 loader 路径） |
| 共享重组件 | `HookManager / ToolExecutor / AgentManager / MemoryManager / QThreadPool` 全局各一份，per-session 状态以参数传入 |
| 事件 | 只发订阅者 + 活动表增量；流式正文用现有稳定前缀+变动尾块（16ms） |

### 会话生命周期

| 动作 | 所有权与结果 |
| --- | --- |
| 创建、分支、切换、移除后重置 | 由主视图在绑定成功后发布一次 `session_bound`。重复绑定不重复通知，找不到目标时保留原视图。临时会话禁止向持久历史创建分支。 |
| 提交、排队、运行 | 每个会话同时最多运行一个请求。全局按可运行队首的入队时间分配空位。排队保留引擎和消息，切换视图不停止任务。 |
| 正常结束 | 服务校验 `request_id`。前后台使用同一成功终态信号，主线程复核会话、事件序号和忙闲状态后续发。 |
| 停止、错误、确认错误 | 活动行变化只更新显示。取消排队不影响本轮提问或审批。回收插话和附件时按来源会话领取，撤回优先按轮次去重。后台错误广播携带来源会话的模型和服务商。 |
| 交接 | 源会话的工具提交一个携带正文和继续指令的动作，源请求正常结束才执行。用户待发队列随交接迁移，之后显式发给源会话的消息仍归原会话。 |
| 冷却 | 无订阅、运行或排队时开始计时。释放引擎后保留历史归属和事件序号，重新绑定可从历史恢复。 |
| 归档、删除、丢弃临时会话 | 对运行、排队或仍在写入的目标拒绝移除。归档期间拒绝新发送，等待在途保存成功后才能删库。完成后仅释放已移除会话的订阅、运行时、队列、缓存、草稿、工作台和定时任务。若已切换到其他会话，保留当前视图。 |

活动条关闭只结束相应活动或确认错误。永久移除经 `ChatBackend.forget_session` 撤销归属，并发布 `session_removed` 通知插件清理。团队成员的停止冷却、重检和草稿均以成员会话 ID 为键。团队工具从执行上下文获取发起会话，后台普通会话不能借用前台成员身份。逐轮保存和自动保存都从会话自身的 metadata.team 读取团队身份与成员快照所属的 run_id。

回归入口为 `tests/core/test_session_lifecycle.py` 和 `tests/ui/test_session_lifecycle.py`。后者需要显式传入测试路径，使用隔离历史和假引擎。

### 会话恢复与后台写入

- 释放过消息体的会话，在追加提问、回复或执行输入钩子之前必须先读回历史。读取失败时保留原来的加载器和释放标记，本次请求可以重试。仅持有索引时不能据此把历史清空。用户主动清空后的空列表仍然有效。
- 批量恢复通过可选的 `SessionBulkFullReadCapability` 读取同一版本的正文和工具参数。普通引用继续使用轻量的 `get_by_ids`。旧引擎没有批量完整读取能力时逐条恢复，单条失败不影响其余会话。已释放的历史索引、损坏的旧版正文都不能作为空会话继续写入。
- 批量读取与单条读取优先使用内存中的完整记录，包含待重试的最新保存。流式会话的进度从消息日志读取。返回的缓存副本可独立编辑。
- 后台按开始读取快照的顺序登记同一会话的写入。复制消息和元数据时不持有历史锁。只有复制完成并进入待写队列的快照才能替换较早版本。显式更新、清空或删除会让尚未提交的旧快照失效。
- 旧窗口的 `save_session` 与 `update_session_by_id` 会先重试同会话中尚未写入的消息，核对规范化后的完整正文。历史列表记录的是对话轮数，不能用来比较消息条数。正文不可读、后台正在复制或已排队时，旧请求会收到保存失败提示，调用方需保留脏标记并刷新会话。主动清空、撤销、删除仍走对应的会话命令。
- 流式片段追加不会递增正文版本。SQLite 写事务内再次核对当前回复，避免旧窗口截掉已有的文字或思考内容、将预览另存成一条独立消息。旧窗口请求过期不影响同一轮后续增量。插话变更保留片段时，历史读取继续以日志为准，直到完整回复提交。恢复时过期的待写副本保留为 `.conflict` 供核对。
- 每张写入票据只能领取一次。交接遇到 `OSError` 时用原票据再交一次。写入失败会记日志，写线程继续处理其他会话。扩展字段无法复制时保留之前的完整快照，等已排队的写入结束再通知后台收尾。收尾通知本身不保证最后一次保存成功。
- 服务迭代派发同步结束或拒绝后腾出的执行槽，避免长队列递归耗尽调用栈。收尾回调可以启动下一轮，上一轮的计时在回调前清除。

相关回归见 [历史恢复](../../tests/core/test_session_message_release.py)、[批量恢复](../../tests/utils/test_session_messages_dedupe.py)、[并发写入](../../tests/core/test_runner_message_snapshot.py)、[旧窗口写入](../../tests/core/test_history_frontend_write.py)和[队列派发](../../tests/core/test_session_runner_dispatch.py)。

### 定时与事件任务

任务归属创建它的会话。切换前台会话不会撤销任务，移除会话会清理它的定时和事件任务。调度器在调用发送能力前复核任务是否仍在表中。取消只影响尚未开始投递的任务和后续轮次，已经进入宿主队列的消息仍按会话队列规则处理。

定时任务的 `queue` 模式等待目标会话空闲。一次状态查询异常只推迟对应任务。错过多个周期时，恢复后只补发一次，成功后沿原计划安排下一次，投递被拒则从本轮起重新计时。工具查询、取消和创建均要求当前会话 ID。取消单条传 `task_id`，清空当前会话传 `all=true`，同时指定两者会返回错误。

回归见 `tests/plugins/test_timer_delivery_integrity.py` 和 `tests/plugins/test_system_timer_scheduler.py`。

### 输入与流式事件的保真规则

- 桌面端提交首条消息前生成请求 ID。点击排队时记录目标请求，服务在同一把锁内检查该请求及后续轮次并入队。原请求还在等待、正在运行或已正常完成时，可以接续。中途出现停止、失败或另一条独立请求时拒绝迟到的续发，原窗口保留可编辑内容。
- 同一会话重复提交相同的 `request_id` 不重复派发。服务跟踪当前请求、待发队列，以及最近结束的 256 个会话各自最后 128 条终态记录。冷却释放运行时后仍可去重。忘记会话、进程重启或记录被淘汰后不再生效。用户主动重试用新 ID。撤回、取消和失败时退回的排队请求也占用近期记录。重投已退回的 ID 返回空串，其他消息仍可跟随正常完成的原轮。派发前还要比对请求对象，防止删除再恢复会话后复用相同 ID。
- Responses 按输出项和内容段核对增量与结束快照，只补齐未交付的后缀。正文冲突或需要倒序插入时报告中断。Chat 的流式和非流式回复都检查截断和过滤，非流式用量只结算一次。Chat 与 Responses 均保留模型给出的拒答原文。Responses 区分输出超限、内容过滤和服务端取消。
- Responses 优先按调用标识匹配参数，只有序号时按输出序号关联。Anthropic 兼容网关只给首包参数时保留该输入，后续收到分片则使用分片。分行 SSE 事件按空行组合，损坏的事件会报告中断。
- 多行输入在发送、排队编辑和历史回填时保留首行缩进与末尾换行。单行输入仍去除首尾空白。历史按最终文本、附件及会话引用进行相邻去重。
- 以上回归覆盖见 `tests/core/test_queue_and_history_integrity.py`、`tests/core/test_model_terminal_events.py` 和 `tests/ui/test_queue_text_integrity.py`。

- 附件只展开本次附件清单能匹配的 `[[文件名]]`。同名文件按输入框内实际位置展开，替换、撤销和重做时同步完整路径。会话引用标题内的双括号不消耗附件。保留正文中其余双括号、代码缩进及路径内部的空格。视觉媒体和文本引用已有独立内容，避免再附一份路径。
- Responses 用 `call_id` 区分并行工具。参数分片用于预览，完整快照覆盖分片。参数结束、条目结束和最终输出中重复出现的同一调用只结算一次。
- Chat 和 Responses 流在零事件时结束会报告空响应。主动取消和正常工具轮有各自的结束路径。文件引用被首帧明确拒绝时，若本次实际用了文件引用且仍有发送预算，则关闭本轮文件复用并改用内联图片。已开始生成的流不会触发这条降级路径。
- 每轮派发时重新绑定引擎回调。服务在分配 `seq` 前校验显式的 `request_id`，旧轮正文、提问和终态均不更新当前会话。排队请求的退回通知仍可到达原窗口。
- 审批和提问的回执携带原请求号、调用号和交互开始时的 `seq`。引擎可以在处理答复时同步发起下一次交互，即使复用了调用号，旧回执也不能关闭新卡片或取消新计时器。其他客户端完成交互时，当前窗口同步收起对应卡片。
- 单次批量拖入或通过插件添加附件时，按编辑器里的引用顺序更新路径，再保存一次草稿。引擎先报错、后拒绝提交时，只恢复未写入会话的提问与附件，保留用户在等待期间输入的新草稿。
- 切换草稿时，即使正文和附件完全相同，也要隔离撤销和重做记录。转交给团队队长时，正文、附件和会话引用一起恢复，核对成功后才清除未被修改的源草稿。
- 输入历史按实际发送的附件记录。每个窗口按发送顺序排队写入，初次读取失败时继续接收新输入，补读时保留仍在队列中的记录。
- 同一草稿在等待派发期间重复回车只提交一次。派发时只清空未被继续编辑的输入。续发的 `RUN_STARTED` 仅表示已分配执行槽，原窗口根据 `followup_accepted` 回执移除队列条目。启动失败时，尚未写入会话的提问保留最后一次编辑和附件，可在原会话重试。
- 服务先释放本轮执行槽，再通知可能同步触发取消的活动监听器，以免旧轮收尾误删下一轮。
- 同一会话按分配序号的顺序投递。订阅者同步停止任务时，其余订阅者仍先收到开始事件。已退订的观察者不再收到积压的事件，单个回调抛错不会阻断后续投递。

离线回归用例在 `tests/core/test_stream_delivery_integrity.py`、`tests/core/test_model_response_completion.py` 和 `tests/core/test_session_tail_and_replay.py`。排队与终态的交错时序见 `tests/ui/test_followup_completion_order.py`。真实窗口发送与本地 HTTP 空流测试在 `tests/ui/test_attachment_prompt_integrity.py` 和 `tests/ui/test_empty_stream_runtime.py`，运行时显式传入路径并使用 `-m ui`。

### 切回正在生成的会话与断流重试

- 运行时在同一次读取中返回已完成的消息、当前正文和思考，以及对应的输出进度。会话服务按请求记录已接收的进度。正文和思考按字符计，每个阶段结束占一个单位。桌面切回时只跳过快照已显示的前缀，合并回调中后续新增的文字照常显示。相邻片段即使文字相同也会保留。
- 网络重试等待期间保留最近一次输出。替代输出到达时，`output_phase_finished` 的 `retry` 阶段只撤回当前调用的正文与思考，不影响已完成的工具轮。默认 SQLite 引擎核对同一会话、同一版本的片段后缀，在同一事务内替换失败片段并写入首个新片段。写入失败时保留原片段，按会话顺序补交。
- 运行 `QT_QPA_PLATFORM=offscreen DRIFOX_SOAK_STEPS=1200 .venv/bin/python -m pytest tests/ui/test_parallel_session_soak.py tests/core/test_parallel_retry_integrity.py` 可检查三会话切换、停止重发、旧回调、断流和 SQLite 回滚。网络测试使用本地构造的 HTTP 响应。

## 7. 进展与迁移分期

- **P0 完成**：本设计文档（含 §9 插件迁移）。
- **P1 完成**：`plugins/session_backend/core/conversation/{events,activity,runtime,service}.py` 纯核心：
  状态机、活动表、订阅/快照、并行调度与冷却释放；`tests/core/test_unified_conversation.py`（13 用例）。
- **P2a 完成**：`ChatBackend` 事件桥（`_wrap_service_bridge` / `_publish_service_event` / `_publish_service_decision`）：
  流式 / 权限 / 问答 / 报错状态实时投影到 `ConversationService` 活动表 + 会话订阅；
  `tests/core/test_backend_activity_bridge.py`（6 用例）。
- **P2b 核心完成（会话级引擎 / 服务派发 / 订阅事件 / 后台落盘）**：
  `SessionRunner`（`plugins/session_backend/core/conversation/runner.py`，挂 `SessionRuntime.runner`）：`start(PendingRequest)` →
  该会话独立引擎 `send_message`，`stop(request_id)` → 引擎停止，`cleanup()` 释放引擎。
  `ConversationService` 派发优先走 `runner.start`、停止/遗忘优先走 `runner.stop`（无 runner 回落 dispatcher/stopper）。
  `ChatBackend`：`bind_service`（运行时释放钩子清理 runner）、`ensure_session_runner`（每会话独立 `UIEngine` +
  `BoundSessionManager(session)`）、`send_to_session`（`svc.send` → dispatch → runner）、
  `_make_service_bridge` 按会话 `session_id` 发布事件 + 无头落盘（`messages_updated` 合并写回 + 持久化，
  `stream_finished`/`error` 持久化；`message_merge.py` 抽共享纯函数，主窗口同源委托）。
  切换当前会话（`set_current_session`）不停已派发的后台会话 run。
  `SessionManager` 为每个会话 ID 只保留一个对象。重开历史会话时替换旧副本，发送按 ID 读取最新的模型选择。
  测试：`tests/core/test_session_runner_dispatch.py`、`tests/core/test_backend_session_runner.py`。
- **P2b UI 接入完成（当前会话引擎绑定 / 切会话不停流 / 切回重建）**：
  `ChatBackend.bind_ui_session(sid)`（`_ui_session_id` 动态分发：服务桥总是执行、UI 回调仅当前 UI 绑定会话；
  `_chat_engine` = 当前绑定会话 runner 引擎；UI 绑定会话为无头落盘让位给 UI 回调避免 merge 双写）；
  发送 `send_message_to_engine` 经 `ConversationService.send`（`allow_blank` 支持纯附件/内部消息）派发到 runner；
  `_switch_to_session_by_id` 不再停流（旧会话转无头继续流），切回由 `_resume_session_stream_ui` 重建流式卡片/
  按钮/哨兵，并按服务快照 `pending`（审批/提问 payload）重建等待浮层；停止/空闲清理发布 `RUN_STOPPED`；
  会话消息恢复优先读取 runner worker 的完整当前轮，服务终态事件补齐切回时的卡片收尾；
  活跃流切换时不以旧 UI 消息覆盖 runner 持有的最新流，后台增量和终态由 runner 持久化；
  共享 `ToolExecutor` 通过执行上下文按 `session_id` 解析工作目录、项目、agent、模型配置、消息、hook 与 token 快照，
  backend 维护会话归属，历史记录本身不作为窗口归属依据；runner 回收后只允许重建本 backend 已接管的会话。
  `session.send` 默认投递到工具所属会话，queue/skip/hook 按目标 runner 与服务排队状态执行；
  定时器保存创建时的 `window_id` 和 `session_id`，工作树切换请求携带发起会话项目并更新该会话目录元数据，
  后台项目操作不会改写前台目录。
  取消判断读取本轮 worker 的取消标记，不随 UI 切换误取消；恢复的历史会话带回 worktree/workdir 元数据；
  UI 绑定会话以服务订阅 pin 住运行时，TabManagerWindow 30s 定时 `sweep()` 冷却回收切走的会话引擎；
  延迟引擎创建/发送兜底走 `bind_ui_session(create=True)`（无 UI 绑定的 CLI 保持旧共享引擎）。
  测试：`tests/core/test_backend_ui_session.py`、`tests/widgets/test_unified_session_ui.py`。
- **P3a 完成（单窗口化）**：`spawn_tab` 路由到唯一视图（session_record→`_switch_to_session_by_id`、
  new_session→`_create_new_session(close_history=True, force_in_place=True)`、branch→`_create_branched_session`）；
  `add_window` 只登记唯一视图（`_windows=[view]`，不再 `panel.add_tab`）；`get_current_window`＝`_single_view()`；
  `_bind_session(sid)` 绑定会话并发布 `EV_SESSION_BOUND`；`_close_window_at` 单窗守卫（关标签=就地新建会话）；
  `enter_new_chat` 复用唯一视图（不再 new OpenAIChatToolWindow / 草稿窗口）。
- **P4a 完成（活动会话条）**：TabManagerWindow `_init_activity_strip` 把 `ConversationService.add_activity_listener`
  经 `activity_changed` 信号投到主线程 → `ActivityStrip.apply`（muted 保护：投影期自动选中不触发切换）；
  `tabSelected(index)`→`strip.session_at(index)`→`_bind_session(sid)`；`tabCloseRequested`→报错行 dismiss、运行行 stop+forget。
  `_update_tab_icon` / `refresh_capsule_for_window` 在活动条模式下跳过（窗口索引不再对应行）。
- **P4b 基本完成（插件 scope / UIHost）**：`WindowServiceRegistry` `scope=` 已支持；回调 ctx 加 `session_id`；
  `_publish_session_bound` 在 UI 绑定成功后发布 `EV_SESSION_BOUND`。`GLOBAL_SCOPE` 是 `GLOBAL_WINDOW_ID` 的别名。
  `UIPluginRegistry` 的 `set_context_provider` / `_build_card_context` / `_make_context_provider` /
  `unregister_window` 接受 `scope=`（与 `window_id` 同时给时双写/双清）；卡片 ctx 必含 `session_id`
  （provider 未给时从宿主当前会话补）。
  作用域调用点切 session_id：`_apply_active_window_switch` 用 `_current_view_session_id() or window_id` 驱动
  `workbench_panel.switch_scope` 与 `UIPluginRegistry.sync_floating_cards_to_tab`（工作台页签集合/浮动卡可见集合/
  工作台卡片 scope 按会话记忆）。`_resolve_tab_scope` 优先使用当前投影的作用域，未投影时再查会话 ID 和窗口 ID。
  新建会话完成时统一调用 `_activate_new_session`。启动草稿获得会话 ID 时，工作台原地转移展开状态、
  自动收起标记、当前页签、插件页和右侧卡片的归属。首发只登记已经显示的视图，保留页签实例和当前布局。
  从已有对话另建会话时，工作台按新会话独立初始化。切回原会话时恢复其页签和选中项。
  `CapabilityPool` host→`UIHost`（`plugins/qt_frontend/ui_host.py`：属性访问动态转发当前活跃窗口；
  `get_ui_pool` 进程一份池；`_build_ui_capabilities` 走进程池）。
  测试：`tests/plugins/test_ui_registry_scope.py`、`tests/plugins/test_ui_host.py`。
  `register_window` 等插件独立窗口方法按设计保持 window_id（不改）。
- **P4c 清理（部分）**：已删单窗口化遗留死代码 `TabManagerWindow._build_new_window`（无调用方）。
  `_windows` 列表（现恒 ≤1 项，仍被切页/活动条/团队路径读取）与 per-window 重组件共享
  （HookManager/线程池/旧共享引擎）留待后续：单窗口化后 per-window 即进程一份，共享改造收益≈0
  且与窗口生命周期耦合深；引擎已按会话 runner + 服务冷却 sweep 管理。
- **P5 main_widget 拆解（进行中）**：`plugins/qt_frontend/widgets/conversation/` 包（Mixin + 共享常量/纯函数），
  `OpenAIChatToolWindow(ToolWindow, 15 个 Mixin)`（2027-01-03 现状：含 Team/ModelSelection/Appearance/Welcome/MessageBatch/HistorySession/HistoryNavigation/MessageActions/Reply/SessionEvents/Project 等；ToolWindow 保持首位基类，兼容 `__mro__[1]` 约定）；已抽：
  - `constants.py`：STREAM_BOTTOM_EVENT_DRIVEN / AT_BOTTOM_TOLERANCE / SCROLL_DIAG / SCROLL_JUMP_SHOW_THRESHOLD /
    SCROLL_MAX_CACHE_TTL / JUMP_SETTLE_* / JUMP_SCROLL_LOCK_*（main_widget 同名 re-export）；
  - `helpers.py`：`image_path_to_data_uri`（原 `_image_path_to_data_uri`）；
  - `history_first_paint_mixin.py`（7 方法）：首屏揭示胶水（`MessageCard` 走 `_message_card_cls()` 动态解析，
    保持 `patch("plugins.qt_frontend.main_widget.MessageCard")` 有效）。视口内的历史占位计入未就绪项，定位后触发可见区同步。
    驻留会话跳过首屏等待，切回时若还有占位也主动同步一次，覆盖滚动条值未变化的情况。
    未渲染的卡片随会话驻留，切回并校准尾段后，只恢复仍在布局中且未渲染的卡片。
  - `reading_position_mixin.py`（4 方法）：会话阅读位置记忆/恢复；
  - `scroll_follow_mixin.py`（33 方法）：贴底判定/跟随、跳转锁、用户滚动输入、回到底部胶囊（`time` 走代理，
    保持 `patch.object(mw, "time")` 有效）；
  - `attachment_input_mixin.py`（21 方法）：输入历史镜像、历史模式附件、附件芯片、多模态组装。
  死代码清理：main_widget 6 个零引用方法 + TabManagerWindow 4 个零引用函数（`_build_new_window` 等）+
  `tests/_bench_tab_spawn.py`；AST 级测试（`test_record_input_history_async` / `test_main_widget_smoke`）改为跨
  mixin 查找。
  真窗回归：`tests/ui/test_unified_session_flow.py`（切走不停流/切回重建/后台落盘/活动表）、
  `tests/ui/test_history_first_paint.py`（20 用例）。注意：worktree 需 `native/bin` 构建产物（已从主仓库复制，
  gitignored），否则渲染器缺失相关 UI 测试失败。
  余下：继续按域抽（模型/智能体、权限/提问浮层、团队、批量渲染与虚拟滚动、命令/快捷键、主题）；
  每批注意三个兼容点：模块级名字被 patch（InfoBar/QTimer/MessageCard/time 等）、`__mro__[1]` 依赖、
  AST 源码测试的查找路径。

## 8. 未决与兼容项

- 团队会话（TeamMail）、子代理会话、fork/分支在 `SessionRuntime` 中的表达（子会话与父会话的关系）。
- 多窗口（`_duplicate_window`）是否保留：短期以「同服务多壳」兼容，长期单壳。
- `is_temp`（临时对话）与草稿会话（唯一新建页）在活动表中的表达。

## 9. 插件系统迁移

当前插件系统对「每窗口/每标签一套」的耦合点（实测）：

| 耦合点 | 现状 | 迁移后 |
|---|---|---|
| `UIPluginRegistry`（273KB，12 个方法带 `window_id` 参数） | `sync_floating_cards_to_tab(scope)`、`_tab_card_visibility: scope→set[card_id]`、`_card_widget_instances[host_wid]`、`sync_workbench_cards_to_tab(scope)`，scope=window_id | scope=session_id（或 GLOBAL） |
| `WindowServiceRegistry`（`window_services.py`） | `_by_window[window_id]` 分桶；`register(key, instance, plugin_name, window_id="")`；如子智能体管理器每窗口一份 | `_by_scope[session_id]` 分桶；`register(..., scope="")` 新参数，`window_id=` 留兼容别名 |
| 能力池 `CapabilityPool(host=self)`（main_widget `_build_ui_capabilities`） | host = `OpenAIChatToolWindow` 窗口实例；`_cap_pool_cache` 每窗口一份（建池即固化，重建后旧池返空） | host = 进程唯一 `UIHost`（EngineHost 19 键 + 会话解析）；pool 进程一份 |
| 插件回调 ctx / `main_widget` 参数 | 带 `window_id`、`main_widget`（窗口实例） | 新增 `session_id`（必填）与 `view`；`window_id`=唯一壳 id；`main_widget` 兼容期指向壳 |
| 事件 | `EV_TAB_SWITCHED(tab_index, window_id)` | 新增 `EV_SESSION_BOUND(session_id, prev_session_id)`；旧事件过渡期同发 |
| 视图级扩展点 | `register_input_button` / `register_content_renderer` / `register_message_factory` / `register_footer_*` 每窗口各实例化一套 | 单套 `ConversationView` 只实例化一份 |
| 插件独立窗口 | `register_window`（`FramelessWindow` 壳） | 不受影响 |
| `window_id` 引用面 | `plugins/` 下 42 个 .py 文件引用 `window_id` | 兼容期不改插件；清理期再逐个改 `session_id` |

迁移顺序（每步可独立回归）：
1. **Scope 键**：`GLOBAL_WINDOW_ID`→`GLOBAL_SCOPE`；`WindowServiceRegistry` 与 `UIPluginRegistry` 的 scope 参数接受
   session_id，`window_id=` 走兼容别名映射（先双写后切读）。
2. **能力池 host**：新建 `UIHost`（唯一），`CapabilityPool(host=UIHost)`；providers 里「读窗口当前
   会话/项目/模型」改读绑定会话快照（`ConversationService.snapshot(session_id)`）；`_cap_pool_cache` 收为进程一份。
3. **回调 ctx / 事件**：ctx 加 `session_id`、`view`；切会话发 `EV_SESSION_BOUND`（`EV_TAB_SWITCHED` 过渡期同发）。
4. **清理**：移除 `window_id` 参数与 `main_widget` 直传；插件侧按 `session_id` 取值。
