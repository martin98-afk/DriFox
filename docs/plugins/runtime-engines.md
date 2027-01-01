# 对话引擎（UIEngine）插件开发指南

先读[四层插件架构](backend-layers.md)。桌面渲染、卡片和信号接线由 `engines` 负责。只需更换主对话循环时，注册
`agent_runtimes` 即可保留原有界面、工具、审批和会话。

## 切换主 Agent 运行时

- 全局从「设置 → 通用 → 消息与输入 → 主智能体运行时」选择。配置项是 `LLM.AgentRuntime`，初始值为 `fox-runtime`。旧配置中的 `builtin` 兼容解析为 Fox，不再加载内置驱动。
- 单个会话从底部模型选择器打开「模型参数 → 当前会话 → 主智能体运行时」，选「跟随全局」、Fox Runtime 或当前已注册的运行时插件。会话覆盖保存在 `metadata.agent_runtime`，跟随全局时删除此键。临时对话仍不落库。
- 主对话在准备输入时绑定一次选择。切换、卸载或热更新对下一次发送生效。已选插件不可用时，本轮临时使用 Fox 并保留原选择。没有可用驱动时报告错误并结束该轮。执行中出错按原有错误路径保存部分回复，禁止回退重跑。
- 桌面和 CLI 主对话共用选择逻辑。团队成员按自己的会话选择运行时。原生子代理按所属会话在任务启动时绑定驱动，保留子代理的轮数策略。外部执行器继续使用其自有循环。

前台和后台交接时，目标会话只继承源会话显式设置的运行时。源会话跟随全局时，目标会话也跟随全局。交接文本不能指定运行时或传递审批。

插件通过 `engine.session` 和 `engine.session.resume` 创建的会话按调用参数 `agent_runtime`、会话元数据、全局配置依次选择驱动。工具列表、超时、权限和 Hook 仍由调用方设置。独立任务使用本轮内存审计，不向其他插件广播运行数据，不读写主对话学习库，也不会触发 Fox 的额外预读和纠正请求。

通过 `engine.stack` 自建执行栈的插件，可以用 `stack.create_config(permission_strategy="auto_deny", hook_policy_id="none")` 创建同样隔离的配置。传入 `agent_runtime="fox-runtime"` 可指定 Fox。传入无效权限策略会报错，省略整个执行器配置时默认拒绝工具。可用 `stack.filter_tools(tools, permission_strategy="auto_allow")` 过滤非交互任务不支持的工具。原有自定义配置保留原选择。

### 注册会话运行时

在清单中声明 `"components": {"agent_runtimes": true}` 和 `"capabilities": ["runtime.register"]`，在 `agent_runtimes/driver.py` 注册提供者。提供者可以同时服务多个会话，每次发送创建独立的执行实例。公开契约见 `drifox_zero.sdk` 的 `SessionRuntimeProvider`、`RuntimeSession` 和 `RuntimeServices`。

```python
class Example:
    id = "example"
    label = "示例运行时"
    native_tools = ()

    def create_session(self, config, services):
        from .session import Session

        return Session(config, services)


def register(pool):
    pool["runtime.register"](Example())
```

实现 `Session.start()`、`interrupt()` 和 `dispose()`。启动必须迅速返回，插件管理线程、进程或异步任务，负责模型请求顺序、工具批次、重试、Hook 和停止。中断时终止正在执行的操作，释放时清理资源。结束时在 finally 调用一次 `services.close(error)`，成功传空串。执行开始后不切换内核重跑。

- 配置包含 `session_id`、`turn_id`、`cwd`、`messages`、`tools`、`native`、`temporary` 和会话私有的 `state`。工具定义采用函数名、描述和参数 schema。延迟工具名由主会话的 `deferred` 提供。只可使用本次授权的工具，不能缓存跨轮次的 services。
- Fox 和 Pi 都调用 `services.complete(messages, tools)` 获得单次推理结果。返回 retry 时由插件决定是否继续。调用 `services.model_info()` 获取模型标识、上下文预算和输出上限。模型服务直接发送实时增量，运行时只需提交一次完整 assistant 事件。
- 通过 `services.emit(event)` 上报 thinking、reasoning、delta、assistant 和 result。流式文本放在 text 中。assistant 的 calls 按顺序提供 id、name、arguments，每次调用必须配对一个带 id、ok 和 text 的 result，拒绝或失败也要配对。宿主负责历史、投影、事件分发和审批归属。CLI、Qt 和 Web 共用全局会话，按会话 ID 订阅并回应提问与审批。
- 插件可实现 `prepare_input(prepare)`，安排调用 `prepare(("UserPromptSubmit", "PreUserMessage", "PostUserMessage"))`。在推理前后通过 `services.hook` 调度 PreAssistantMessage 和 PostAssistantMessage。调用工具前先报 assistant，再调用 `services.hook("PreToolUse", {"id": cid})`，尊重 blocked 和 target。只有 native 集合中的目标可以经 `services.authorize(cid, name, args)` 取得一次许可后由插件执行。其余调用通过 `services.invoke(cid, name, args)` 转给 Python、MCP 等工具提供者。执行后调用 PostToolUse，按返回内容回传结果。原生执行需要遵守沙箱、角色和工作目录限制。第三方同名工具沿用其注册实现。
- 通过 `services.cancelled()` 检查取消，`services.pending()` 领取会话排队消息与 Hook 输出。完成或取消时由运行时触发 Stop，运行时限制续轮次数。审批、提问、取消和新输入均按会话隔离。

[Fox 插件](../../plugins/fox-runtime/agent_runtimes/fox.py) 使用本地 fox-runtime 包的 AgentEngine、HookRegistry 和 create_coding_tools。源码环境用 `uv sync` 同步依赖。可通过[独立回放插件](../../benchmarks/harness/reference_driver.py)对照最小实现。联调至少覆盖交错的两个会话、流式输出、工具失败、审批拒绝、停止与释放。

### 模型服务与供应商适配

运行时选择和模型选择可以分别绑定。前端提交会话选择并展示统一事件，供应商的鉴权、协议、请求序列化和流式解析由模型服务实现。使用 DriFox 模型服务时，单次推理依次使用模型适配器、序列化器、传输和流式解析器。更换供应商无需改动前端或工具注册。

只有运行时显式声明 `prefetch_reads = True` 且工具参数兼容时，才可使用宿主首轮文件预读。Fox 启用预读，Pi 自行决定何时调用原生工具。

Fox 和 Pi 默认共用 DriFox 单次推理服务。Pi 通过 SDK 注册自定义模型提供者，把上下文和原生工具定义传给 services.complete。流式增量直接到会话事件流，完整推理结果回到 Pi 决定工具和下一步。供应商地址和密钥留在模型适配层，无需本地 HTTP 代理。接入其他模型提供者时仍需确认工具调用、图像和推理字段支持情况。

### 运行中的用户插话

桌面插话和 `session.command` 的 `interject` 都校验目标会话、活动请求 `request_id` 和本条消息的 `turn_id`。前两者决定谁能接收，后者用于去重、撤回和预写确认。投递被拒时保留输入。普通排队消息仍在当前任务结束后发送。

每次运行有独立的投递许可。收到插话时，宿主唤醒当前推理的网络读写或退避等待。运行时通过 `services.complete(messages, tools)` 获得新指令下的结果，无需处理内部转向或重新提交旧计划。已显示的半截回答留在对话中并标记为 `_interrupted_by_user`，后续请求跳过它。尚未完成的工具参数不会产生工具调用。恢复时依次处理多条输入，保留附件和用户消息钩子。

运行时应继续在工具批次结束及收尾前调用 `services.pending()`，并按原协议处理调用许可和结果配对。在用户插话时，等待中的工具审批以拒绝结束，宿主在开始执行和授权后复核消息。已启动的外部操作可能继续执行，保留它们的真实结果。主动停止优先于插话。未消费的输入可撤回，关闭时只回收该请求剩余的输入。

接入自有网络连接的运行时仍需自行唤醒其阻塞调用。使用宿主传输时，阻塞读写绑定单次请求控制器，响应归还连接池后解除绑定。验证入口为 `tests/plugins/test_runtime_interjection.py`、`tests/plugins/test_session_protocol_process.py` 和 `tests/ui/test_interjection_flow.py`。指定 `DRIFOX_TEST_PI_PLUGIN` 为本地 Pi 插件目录可同时验证真实 Pi SDK。

### 团队和原生子代理

模板组队和工具组队都继承发起会话的显式选择。后续加人优先读队长的会话选择。未指定时仍跟随全局，成员可以在自己的会话中单独切换。团队开启新任务时保留各成员的选择。成员身份、队长审批、沙箱、工作目录校验与消息路由继续使用 DriFox 的既有机制。

子任务使用同一 create_session 契约，配置增加 role 和可选的 grant。宿主按角色筛选工具并保存检查点。提供者可以实现 delegate(session_id, task_id, role, allowed) 创建委派授权，主任务许可不能沿用。Fox 为子任务创建独立引擎。子任务工具通过受委派的调用端口执行。

### Fox Runtime 的工具并发

Fox 默认并发调度同一次模型回复中的全部工具调用，包含原生命令、文件读写、外部插件和延迟加载的工具。单次调用不额外创建线程。并发批次中的同步操作使用事件循环的线程池，原生命令使用异步子进程。每项单独执行钩子、权限校验和结果配对。界面按实际完成时间更新，历史和下一次模型请求按调用顺序排列。

同一路径的文件读写、共用答复通道的交互、主会话中声明 `ordered_calls` 的同名工具仍按序处理。命令之间以及命令与文件工具之间的依赖无法自动推断，依赖前一步结果时应分轮调用。已启动的同步插件需要自行响应取消。

脚本内部的并行规则见 [脚本调用](../../plugins/system-ptc/README.md)。`tool.read` 的 `dispatch_info(name)` 只返回名称、注册身份和默认脚本并行资格。注册身份随工具换代而变化，资格在执行前重新检查。

### Fox Runtime 的四项能力

选中 Fox 后四项同时启用。Fox 会话在第一次推理之前创建本轮观察器。
宿主负责消息显示、工具注册、沙箱判定、队长审核和授权范围。进入交互审批后，会话连接通过 `permission_service` 取得 `approval_backend` 提供的 `ApprovalBroker`，等待一次决定。不同运行时沿用同一审批机制，审核超时和人工回退由对话服务协调。其它驱动不写 Fox 专属审计库。

每个会话连接单独持有 broker。先注册调用再通知前端，避免快速回复丢失。前端经会话层核实归属、轮次和调用编号，批准、拒绝与取消只有第一个有效。提前停止或子工具超时时撤销挂起请求，拒绝原因只随本次结果返回。原始参数留在宿主内存，不进入审计服务。提问继续使用独立的问答通道，前端可以通过 [session.interaction](capabilities.md) 统一读取并回应两类请求。

| 能力 | 可检查的记录和执行规则 |
| --- | --- |
| Run Lineage 运行谱系 | 每轮有独立的运行 ID、顺序号、相对时间、步骤和终态。同一会话关联最近一次已存档的 Fox 运行。嵌套调用、工具返回的子任务和线程 ID 以引用关联，不复制子任务私有历史。 |
| Context Ledger 上下文账本 | 在 `ingest`、`send` 和 `ui` 记录消息投影、移除的片段、工具定义及上下文策略的用量变化。按可见序列化字节数除以 4 向上取整估算，无法映射来源的变换标记为 `opaque`。模型返回的数字用量单独记录在 `usage`。 |
| Capability Lease 能力租约 | 通过宿主审批后才能签发，绑定会话、运行、步骤、角色、工具、调用 ID、工作区、参数和解析后的目标路径。最多 60 秒内开始执行，受更短的宿主期限限制。使用一次即消费，钩子改变目标时拒绝执行。嵌套调用单独检查，结束时撤销剩余许可。 |
| Evidence Graph 证据图 | 把工具、结果、文件或命令目标、产物及子任务引用关联起来。只有最后一次发送上下文中可见的结果才与回复建立 `in_context` 边。它说明模型可以看到哪些结果，无法证明模型采纳了某条证据或结论正确。 |

普通会话在回合结束后通过 `storage.data_dir` 保存到数据目录下的
`plugin_data/fox-runtime/runs.sqlite3`，整个库最多保留最近 512 次运行。保留工具名、策略、用量、状态和摘要引用，
不保存聊天正文、工具参数原文、文件内容或凭据。临时对话仅在内存处理。存储不可用时保留原会话流程。
这份审计记录不提供进程崩溃后的逐步重放，续聊使用宿主会话历史。

在仓库根目录可只读查看最近记录，或把 `RUN_ID` 替换为首条命令输出中的 `run` 值查看详情。
支持 `--session` 按原会话 ID 过滤，使用 `--db` 指定其他数据目录下的文件。

```bash
.venv/bin/python -m tools.fox_audit --limit 10
.venv/bin/python -m tools.fox_audit --run RUN_ID
```

### Fox 的并行工具回传

同一次模型响应可能声明多个工具。会话、界面和 Hook 仍逐项取得结果，执行与审批顺序不变。Fox 主会话用 Chat Completions 续发时，宿主依据本轮模型实际返回的调用 ID 列表，尝试还原单条 `assistant.tool_calls`。重复的非空 `reasoning_content` 完整回传一次，随后按原顺序回传所有工具结果。该过程只创建发送副本，不把历史中相邻的不同响应推断为同一批。

遇到 ID 重复、缺少结果、顺序或推理不一致、额外的中间正文、签名字段或插话时保留逐条发送。单个工具、无推理字段、宿主预读和 Responses 协议继续走原路径。没有依赖任务类型的触发词，也不会要求模型必须使用工具。参见[实测与配对口径](../../benchmarks/harness/FOX_GUIDANCE.md)。

### Fox 可选服务与 Hook

从 0.4.0 起，Fox 通过能力池发布下列服务。消费方在自己的清单里逐个声明用到的 ID，前缀统一为 `service.fox-runtime:`。服务可用与当前会话是否选用 Fox 是两件事。读到的是这个会话最近一轮 Fox 的记录，切至其他运行时不会生成新的 Fox 记录。缺少授权、未加载、临时对话、尚未运行或没有匹配任务时，消费方保留原功能。

| 名称 | 用途 |
| --- | --- |
| `describe()` | 版本、服务代次、可读项目和 Hook 覆盖范围 |
| `summary` | 运行 ID、状态、步数、许可消费、拒绝、核验、缺口类别数、工具失败、读取复用、纠正事件和发送投影次数。智能体轨迹、团队看板与历史悬停预览按会话读取 |
| `lineage` | `parent_run_id` 指向上一次关联运行。子任务的 `delegated_by` 按同会话中成功派发工具返回的任务 ID 关联发起运行，回执到达前可能为空 |
| `context` | 上下文投影和发送次数、末次与累计请求估算量。估算值与模型计费数据分开 |
| `permissions` | 请求、批准、拒绝、取消、许可消费与校验失败次数。团队抽屉向成员悬停提示追加批准和拒绝数 |
| `evidence` | 证据图的节点和边数、结果数、失败数、已核验数与缺口数 |
| `strategy` | 预读策略是否启用、历史样本数、读取复用与纠正次数 |
| `hooks` | 按 `run_id` 与 `after` 增量读取事件。子代理会话卡的工具次数提示显示最近 8 个事件 |
| `subscribe` | 主线程按会话订阅同一事件视图，返回取消订阅函数。服务换代自动清理，回调抛异常时只断开该订阅 |

0.5.0 新增两个只读查询。服务发布在 `ui` 入口。工具可用公开 SDK 的 `pool_for(surface="ui")` 获取同一插件获准的服务，服务卸载或授权撤回时应省略对应信息。

- `receipts(session_id, call_ids)` 在该会话最近一轮 Fox 主运行中匹配指定的写入调用，最多传入 512 个 ID，重复项去重。只返回匹配数与回读通过数，没有匹配则返回空值。文件变更插件只传当前卡片的调用 ID，回读结果不表示测试覆盖或审查通过。
- `totals()` 统计服务本次加载以来已经结束的主回合，含完成、工具失败、拒绝、核验、读取复用、纠正事件和发送投影次数。子代理、临时对话和隔离任务不计入，卸载重载后清零。插件自检可使用 `plugin_inspect(action="detail", plugin="fox-runtime", include_runtime=true)` 读取。常规检查不调用 Fox 服务。

其他分会话查询形式为 `read(session_id, task_id="")`，主会话省略 `task_id`。数据来自内存，最多 128 个会话或任务条目，每条保留最近 256 个 Hook。`hooks` 中的 `reset` 提示已经换轮，`truncated` 提示旧事件已被淘汰。订阅按 150 毫秒间隔读取最近一轮，适合界面展示，快速连续换轮可能合并或跳过早先的轮次。服务不传出消息、工具参数、文件内容、租约对象或审批接口。

以下代码在已绑定插件作用域的能力池中启用可选订阅。清单声明 `service.fox-runtime:subscribe`，会话切换或关闭时释放订阅所属的作用域。

```python
def watch(pool, session_id, on_events):
    key = "service.fox-runtime:subscribe"

    def setup(ready):
        if key in ready:
            return ready[key](session_id, on_events)

    return pool.inject([], setup, optional=[key])
```

Fox 独立引擎定义 16 种 Hook。绑定 DriFox 后发布其中 14 种只读事件。

- 直接读取 Fox `HookRegistry` 的 `run_start`、`before_model`、`after_model`、`run_end` 和 `run_error`。模型事件包围一次推理步骤，可能含预读或重试，不能当作 HTTP 请求计数。
- 取消终态单独报告 `run_cancelled`。`before_context` / `after_context` 包围账本投影，`approval_requested` / `approval_resolved` 记录权限判定，`before_tool` / `after_tool` 对应许可消费和结果回填。拒绝工具时不会报告已经调用。`delegation_start` / `delegation_end` 记录子任务生命周期。
- `session_start`、`session_end` 由长期会话的宿主管理。DriFox 的 `SessionStart`、`PreAssistantMessage`、`PostAssistantMessage`、`PreToolUse`、`PostToolUse`、`Stop` 等继续在原触发点执行。需要修改输入或阻断执行时使用原宿主 Hook。Fox 服务订阅回调的返回值不会改变执行和授权。

用 `QT_QPA_PLATFORM=offscreen .venv/bin/python -m benchmarks.harness.fox_desktop --subagent` 检查单会话覆盖、父子运行关联和工具回传。改为 `--team` 检查成员会话、队长审批和协作。两者都只在临时应用目录使用本地回环模型。[五组桌面对照记录](../../benchmarks/harness/fox-services-desktop-20261227.jsonl)另含流式热更新、上下文整理以及 Qt、标准输入输出和 HTTP 之间的续聊。

如需联调社区插件，可在宿主仓库指定可信的 DriFoxPlugins 源码目录，按实际清单创建隔离能力池。下列测试加载 6 个只读消费插件，检查 Fox 卸载后的行为，并在真实工作线程中用本地模拟回复对照 AutoLoop 和任务看板的两种运行时。

```bash
DRIFOX_COMMUNITY_SOURCE=/path/to/DriFoxPlugins QT_QPA_PLATFORM=offscreen \
  .venv/bin/python -m pytest tests/ui/test_fox_community.py -m ui
```

### 选中 Fox 后自动启用的六项策略

Fox 0.5.0 沿用宿主的会话、模型、审批、工具卡和历史消息。以下行为只在选择了 Fox 的会话内生效。切换至其他运行时后，新回合不读取或写入 Fox 的学习记录。

| 方向 | 何时生效 | 边界 |
| --- | --- | --- |
| 避免重复执行 | 同一回合并发或连续读取同一小文件时共享快照。相同参数的已失败编辑先核对原文再重试 | 仍检查每次调用的权限、文件身份、当前引用和元数据。只缓存完整普通文本读取，文件不超过 64 KiB，最多 16 项。写入、插话后失效 |
| 上下文选择 | 在用户明确点名输入的合并、按规则修改等任务里，可先通过工具调度器读取至多 4 个、合计不超过 4096 字节的文件。发送时折叠仍在同一请求里可见的重复结果，保留文件引用 | 只使用用户消息里的明确路径。权限、工具来源、工作区、预算或读取范围不符合时交给原模型循环。模型看到的副本可以变化，原始历史和 UI 仍保留完整结果 |
| 完成验收 | 匹配到明确的写入或运行测试要求，检查原生工具的回读字节、最后一次改动后的测试摘要与退出码。明确限定单整数时同时检查格式 | 已写入只能证明落盘。格式正确也可能算错。对明确要求保留原返回值的部分 Python 单行条件表达式，写入前额外比较常量分支。不会执行待编辑源码 |
| 本轮核对 | 对写入和测试回执进行本地核对，不追加临时纠正提示 | 需要验收时暂缓发布草稿。部分工具失败或被拒时，执行过程保留调用结果，不因附带记忆写入等失败追加通用警告。明确委托的测试步骤按本轮回执核对，只查询帮助、版本、收集用例或没有可信测试摘要的成功命令不能证明通过，未执行或未确认通过时标明缺口，拒绝将未结清测试写为通过；附带测试已有失败回执时也拒绝矛盾的成功声明。仍核对仅回复“已完成”等简短确认，不自动重放操作 |
| 子 Agent 隔离 | 宿主子任务使用独立工具清单和一次性许可，校验所属会话、任务、角色、工具、参数与目标 | 仍经过原有的沙箱及审批。换目标、重复使用或任务结束后拒绝执行。第三方自建执行器需自行实现隔离 |
| 历史策略学习 | 比较预读并精简发送副本与由模型选工具两种策略。按工作区、角色、模型配置和任务结构区分样本 | 只更新本机策略记录，不更新模型权重，不修改代码，不从其他项目或模型借用成绩 |

首次匹配从预读开始。已有 3 条样本时试用另一种策略，之后同一策略连续使用 7 次就再做一次对照。最近一次未通过时优先切换。两种策略都有样本后，按最近 24 条的回执通过率、通过任务耗时中位数、请求次数、用量依次选择。若某种策略仅成功一次，且那次耗时落在另一种策略的实测区间内，同通过率时优先比较请求次数和用量，再比较耗时。缺用量时跳过用量比较。任务被打断、拒绝授权或取消时不用于学习。仅在可持久化且有实际操作和可检查结果的匹配任务上积累经验。

回执通过是暂定判断。若用户在同一会话中明确指出“上一轮的结果不对”，系统标记该会话最近一条关联的 Fox 运行有误。下一次匹配的任务会重新选择策略。反馈只作用于仍可关联到的学习样本，不推断含糊评价。临时会话、归档失效或最近一次 Fox 运行没有学习记录时无法跨轮更新。

通过上面的只读命令检查 `strategy`。首次、沿用、对照试用、失败后切换及按历史比较分别显示为 `cold`、`retain`、`compare`、`recover`、`measured`。`accelerated` 表示当时选择的策略，`reused` 统计读取复用，`gaps` 列出未满足的条件，`prior_rejected` 表示上轮受到负反馈，`receipt_check` 只描述当时的宿主回执。外部基准的标准答案不会回传给运行时。

实测与复现见[六项策略与同模型对照](../../benchmarks/harness/FOX_ADAPTIVE.md)，也可查阅[此前的四项能力基准](../../benchmarks/harness/FOX_GOVERNANCE.md)。

---

## 1. 插件结构

引擎插件目录（用户根 `~/.drifox/plugins/<name>/` 或社区仓 `plugins/<name>/`）：

```
my-engine/
├── .drifox-plugin/
│   └── plugin.json        # 必填：name / version / components.engines
├── engines/               # 必填：运行时组件目录
│   └── my_engine.py       # 暴露 register(registry)，注册 ClassEngineFactory
├── icon.svg               # 可选：设置卡图标
├── icon_dark.svg          # 可选：浅色主题
└── README.md
```

**`plugin.json` 最小模板**：

```json
{
  "name": "my-engine",
  "version": "1.0.0",
  "type": "user",
  "components": {
    "engines": true
  }
}
```

主程序（`PluginManager`）看到 `components.engines: true` 即交给
`runtime_component_loader` 扫描 `engines/*.py`。

> **重要**：替换类必须 `isinstance(UIEngine)` —— 见 §3 安全网。引擎不是无依赖的
> "引导插件"（如 LoopPolicy），它的"默认实现"就是内置类本身；零插件时
> `EngineRegistry` 无注册，`create_engine_for_slot` 直接回退内置 `ChatEngine`，
> 行为完全不变。

---

## 2. `EngineFactory` 契约

`plugins/session_backend/contracts/dialogue_engine.py` 定义：

```python
@runtime_checkable
class EngineFactory(Protocol):
    id: str                                # 目标槽位（当前仅 "ui"）
    def create(self, **kwargs) -> Any: ... # kwargs 与 UIEngine.__init__ 完全一致
```

| 槽位常量 | 值 | 说明 |
|---|---|---|
| `ENGINE_SLOT_UI` | `"ui"` | 主程序 `ChatEngine`（plugins/session_backend/core/engines/ui/engine.py） |
| `ENGINE_SLOT_GATEWAY` | `"gateway"` | 仅保留旧常量。IM 通过 `session.background` 复用宿主会话 |

UI 引擎处理用户发送时，将 `send_message` 收到的 `_turn_id` 透传给 `ChatSession.add_user_message`。该字段随用户消息保存，供历史刻度、撤销和文件更改统计定位提问。没有传入标识时，会话会为新提问分配 UUID。旧消息和书签继续使用原有定位方式。

**便捷工厂 `ClassEngineFactory(slot, cls)`**：直接包装引擎类，
`create(**kwargs) == cls(**kwargs)`。绝大多数场景用它就够了。

---

## 3. 安全网（isinstance 校验）

`create_engine_for_slot(slot, fallback_cls, **kwargs)` 三条回退路径：

1. **无工厂** → 直接 `fallback_cls(**kwargs)`（零插件时零行为变化）
2. **工厂 create 抛异常** → 记录错误 + 回退内置
3. **产出实例非 `fallback_cls` 子类** → 记录错误 + 回退内置
   （**替换类必须继承内置引擎** —— `main_widget` 对引擎有大量属性 / 回调接线，
   鸭子类型不足以保证兼容，`isinstance` 是硬约束）

> 运行中的引擎实例不热替换 —— `ChatBackend._chat_engine` 与
> `IsolatedContext` 持有的实例在创建期固化；插件更新后仅影响后续创建。
> 切窗口 / 重启会话才生效。

---

## 4. 最小可工作模板

`engines/my_engine.py`：

```python
# -*- coding: utf-8 -*-
"""自定义对话引擎示例（继承内置 ChatEngine，叠加日志/统计）。"""

from drifox_zero.sdk import ChatEngine, ClassEngineFactory, ENGINE_SLOT_UI


class MyEngine(ChatEngine):
    """最小继承即可工作；按需覆盖 _stream / _assemble_messages 等钩子"""

    async def stream_chat(self, *args, **kwargs):
        # 在内置行为之前 / 之后插入自定义逻辑
        async for chunk in super().stream_chat(*args, **kwargs):
            yield chunk


def register(pool):
    pool["session.engine.register"](ClassEngineFactory(ENGINE_SLOT_UI, MyEngine))
```

加载器通过 `session.engine.register` 登记实现，来源固定为 `plugin:<name>`。`ChatBackend._deferred_create_engines` 与
`IsolatedContext.create_chat_engine` 通过 `create_engine_for_slot("ui", ChatEngine, ...)`
拿到实例 —— 无插件时直接 `ChatEngine(...)`，行为不变。

---

## 4.5 通过 `services` 获取对话执行栈（替代 deep import）

引擎 / 长任务插件拿到 `ctx["services"]` 后，可以（且推荐）经
`services["conversation_stack"]()` 拿到对话执行栈工厂，按契约产 `ConversationCore`
/ `SessionExecution`，不再 `from plugins.session_backend.core.conversation import ...` 做模块级
deep import：

```python
# plugins/<your-plugin>/engines/worker.py
stack = tool_ctx["services"]["conversation_stack"]()
core = stack.create_core(policy=..., tools=..., config=...)
executor = stack.create_executor(core=core, permission=...)
```

契约声明见 `plugins/session_backend/contracts/conversation_stack.py`（`ConversationStackFactory`
Protocol，`create_core` / `create_executor` 签名），`tests/plugins/test_conversation_stack_contract.py`
防签名漂移。`EngineHost` Protocol（`plugins/session_backend/contracts/engine_host.py`）的
`conversation_stack()` 方法已声明，插件作者以 Protocol 为准做静态类型检查。

**为什么走 services**：避免插件 `import plugins.session_backend.core.conversation.*` 把主程序内部
模块绑死——主程序对话栈重构 / 内部类迁移时插件不必跟改；同时便于主程序统一
注入（如未来按窗口 / SessionLease 限定栈实例）。

**autoloop 已消费**：详见 `drifox-plugins2/plugins/autoloop/autoloop_core/worker.py`
与 `adapter.py`，撤掉了 `ConversationCore` / `SessionExecution` 两类模块级
import，改为栈工厂调用。

---

## 4.6 通过 `services` 获取服务商配置（含明文 API_KEY）

插件需要「切到某个服务商跑一次性 LLM 调用」（模型下拉 / 提交描述生成等）时，
**必须**经宿主服务取配置：

```python
services = ctx["services"]                      # 浮动卡 / 输入按钮 context 均含
cfg = services["get_provider_config"]("MiniMax", "MiniMax-M2.7")
# → {"API_KEY": "sk-…明文", "API_URL": "…", "模型名称": "MiniMax-M2.7", …}
client = build_openai_client(api_key=cfg["API_KEY"], base_url=cfg["API_URL"])
```

参数：`provider` 支持 config_id / display_name / provider_name（五级匹配），
空串表示当前窗口服务商；`model` 空表示该服务商当前模型，非空时模糊匹配回填。
未知 provider / 无可用配置返回 `{}`（**不静默串到别的服务商**）。

**为什么不能用磁盘读取**：`SecretMode` 非 `none` 时，`~/.drifox/app.config` 里
的 `API_KEY` 是密文（`password` 模式 `enc:v2:…`）或空串（`keyring` 模式密钥已
移入系统凭证库）。插件 `json.load` 该文件拿到的 key 直接当 Bearer token 发出，
表现为 **401 `log in fail: Please carry the API secret key`**。只有主程序内存态
持有解密后的明文，`get_provider_config` 是唯一的正确通道。

磁盘文件仍可用于读取**非密钥字段**（`provider_name` / `模型列表` 等），用于渲染
「服务商:模型名」下拉选项；密钥字段一律走服务。

个人云同步会复制完整供应商配置和 `LLM.ModelOverrides`。`password` 模式的 API Key
放入同密码加密的密钥包；`keyring` 和 `none` 模式按 `app.config` 的明文值上传到私有仓库。
因此非 `password` 模式的仓库文件会直接包含 API Key。
首次绑定会采用云端 `General.SecretMode`。如果本机密钥尚未解锁，会先保留密钥，验证密码
后再完成模式迁移和同步。模型参数按模型和字段合并，保留两端分别修改的设置。

> 免鉴权服务商（如 OpenCode 免费模型）API_KEY 本就为空，`build_openai_client`
> 会剥掉 Authorization 头，此时空 key 是正常的，插件不应以「key 为空」判失败。

---

## 5. 高级用法

### 5.1 完全自定义工厂

不继承内置类时（**注意**：会被 §3 安全网回退，需同时继承 `ChatEngine`）：

```python
from drifox_zero.sdk import ChatEngine, ENGINE_SLOT_UI


class MyFactory:
    id = ENGINE_SLOT_UI

    def create(self, **kwargs):
        # 自定义构造（如按 config 选不同子类 / 注入额外依赖）
        return ChatEngine(**kwargs, _extra_marker="my-engine")


def register(pool):
    pool["session.engine.register"](MyFactory())
```

### 5.2 多槽位

`EngineRegistry` 按 `factory.id` 路由到不同 `create_engine_for_slot(slot, ...)`
调用点。当前宿主使用以下槽位：

| 槽位 | 创建入口 | fallback 内置类 |
|---|---|---|
| `ui` | `ChatBackend._deferred_create_engines` / `IsolatedContext.create_chat_engine` | `plugins.session_backend.core.engines.ui.ChatEngine` |
未来新增槽位（如独立流式引擎）会在 `dialogue_engine.py` 加新常量 +
`engine_registry.create_engine_for_slot` 多分支，插件按需切换 `factory.id`。

### 5.3 user 根覆盖 system 根

`runtime_component_loader` 与 provider_loader 同构：user 根插件覆盖 system 根
同名实现（`user > system`）。同名引擎插件放 `~/.drifox/plugins/` 即可覆盖内置行为，
无需修改主程序代码。

### 5.4 热重载

`builtin_reloaders._reload_engines` 与 `_reload_model_adapters` 同构：删除路径
`unload_plugin`（精准注销 + 跨根覆盖恢复），更新路径 `reload_plugin`（卸旧 +
恢复覆盖 + 重注册最新 def）。`engines/*.py` 改动触发 watcher 重扫，与其他
运行时组件一致。

### 5.5 kwargs 契约

`create_engine_for_slot("ui", ChatEngine, **kwargs)` 的 kwargs 与
`ChatEngine.__init__` 完全一致。当前主程序唯一调用点（`backend.py`）传入的字段：

| kwargs | 来源 | 说明 |
|---|---|---|
| `session_manager` | `ChatBackend` | 会话管理器（必填） |
| `get_model_config` | 同上 | 模型配置回调 |
| `tool_resources` | 同上 | 宿主绑定的会话工具资源，插件使用 `engine.stack` 时由工厂注入 |
| `agent_manager` | 同上 | Agent 管理器 |
| `get_chat_cards` | `ChatBackend` | 从可选文本回调构建卡片上下文，未提供时返回空字符串 |
| `worker_callbacks` | `ChatBackend` | 走 `_flush_pending_engine_callbacks`（本地 API 已改经会话服务驱动 `ChatBackend`） |
| `backend` | `ChatBackend` | 后端引用 |

替换类的 `__init__` 必须接受这些 kwargs（多余的用 `**kwargs` 兜底或显式 `super().__init__(**kwargs)`）。

---

## 6. 测试建议

端到端测试覆盖链路见 `tests/plugins/test_e2e_engine_plugin.py`：

1. 临时插件目录 + `ReplacementEngine`（非继承 `ChatEngine` 的替身）
2. `loader.scan_roots` → 工厂入 registry
3. `create_engine_for_slot` 产出非继承基类 → 安全网回退内置
4. 替换为 `CompatibleEngine(ChatEngine)` + `reload_plugin` → 替换生效
   （通过 `sys.modules` 取到插件模块的类对象做 `is` 断言）
5. `rmtree` + `scan_roots` → factory 清理 → 回退内置

第三方插件可借鉴：用 `tmp_path` 构造临时插件目录 → 加载 → `create_engine_for_slot`
拿实例 → `assert isinstance(engine, ChatEngine)`（安全网已确保兼容性）。

---

## 7. 引擎槽位选择（预留，暂无 UI）

按用户决策：**当前不提供设置页选择卡**，仅开放查询接口——

- `EngineRegistry.get_source(slot) -> str`：查询槽位当前注册来源（`"plugin:<name>"` / `""` 表示内置）
- 同槽位多插件竞争时按注册序（后者覆盖前者），无用户选择入口

若未来需要选择 UI：挂载 `EngineSlotCard`（已从本版移除），实现
`activate_source(slot, source)` 激活源过滤，并在会话引擎创建入口消费 `Settings.engine_slot_<slot>`。

---

## 模型连接与重试

主对话和子代理在下一次调用内置传输器时检查系统和环境代理设置。代理地址或绕过列表发生变化时，旧连接池会关闭。同一端口切换节点后，如果发生可重试的网络错误，也会重新建连。正在传输的请求不会因为代理切换而自动重发。

主对话和子代理每次模型请求最多发送 6 次（首发 + 最多 5 次重试），鉴权刷新和参数降级也占用发送次数；重发和退避共用 600 秒总时限。收到成功响应头后，遇到 `RemoteProtocolError`（例如 `incomplete chunked read`）或 `ReadError` 会重新发送当前请求，不是从断点续传，服务商可能再次计费。读取超时、主动停止、配额耗尽不因此重发，上传超时仍最多补发一次。

桌面在聚焦输入框编辑时，将服务商配置 ID 和模型名交给执行端预热 SDK，不传草稿。启用模型实现插件的「提前准备和短时复用模型连接」及「输入时提前建立聊天模型的 HTTPS 连接」后，对有密钥的远程 HTTPS Chat 端点提前握手。代理和目的服务能看到建连，发消息前不发模型密钥、提示或推理请求。仅保留一份未使用的客户端，30 秒过期。模型、地址、密钥、证书环境、代理或传输设置变化时不交接。已经存在同会话连接时优先复用。输入期间的网络预热可单独关闭。

排查首字时查看消息的 `_model_transport`。输入期候选被接管时记录 `draft_client`，提前建连成功记录 `preconnect_ms`，发送路径实际等待记录 `prepare_wait_ms`。阶段可能并行，不能累加。普通 HTTP 路径中的 `tcp_ready_ms` 到 `tls_ready_ms` 包括可能的代理隧道时间。Fox Runtime 提示中的首字保留本轮第一个有效值，包括思考、正文或工具事件。

网络故障后的 TCP 连接和 TLS 握手各最多等待 10 秒，首发和模型响应读取超时不变。Qt 重试条先显示退避倒计时，再显示本次重试已用时间。切回后台会话会恢复当前进度。若显示“代理连接失败（503）”，表示代理未能建立到目标的隧道，应检查代理线路。

## 上下文插件如何组合

启用上下文插件后，宿主按阶段组合已注册的处理层。每次投影只用一份预算。唯一声明 `request_projection = True` 且 `required_tiers` 齐全的解析器自动生效。缺少必需层或多个请求投影策略冲突时，默认回退到内置预算。代码显式调用 `set_active_resolver` 的选择优先。

同时启用内置上下文处理和会话上下文管理插件时，工具结果入库先执行通用规范化和长结果落盘，再按单条预算裁剪工具输出。`replaces` 仅在该层生效时替换内置 JSON 骨架化和截断，避免同一结果被重复处理。发送和用量预览共用历史压缩及消息规范化，只有发送可以请求模型摘要。

压缩后的会话会保存最近一次完成回复时的输入用量、计量范围和原文指纹。续问时先校验模型、系统提示、工具预算及已计量的消息，匹配后以服务端输入用量加新增消息估算判断压缩线。缺少有效计量时按重放摘要后的消息估算。超过硬预算时仍需收缩。前置步骤补齐或过滤工具消息时，压缩层与原始会话分别校验各自的消息范围。

上下文圆环在工具批次完成、思考或正文流入时按秒合并刷新。后端只读当前会话的运行时快照，完整工具批次参与上下文投影，尚未提交的流式片段只计入返回副本。等待审批时不轮询。圆环展示已用上下文占有效窗口的比例，和页脚的本轮输出量分开统计。

上下文圆环和用量钩子只展示已经生效的压缩结果。历史压缩插件收到 `view.replay_only` 时应仅复用有效检查点，不能提前生成下一轮摘要。设置页试跑仍可预览压缩效果。百分比压缩线按原始窗口计算，圆环占比按有效窗口计算。

长任务运行时，修改当前模型的上下文长度或上下文插件的压缩线，在下一次模型请求准备时生效。包括同一轮中执行工具后继续请求的情况。已经发出的流不会被中断，纯文本回复结束且没有续请求时，下一次发送才检查压缩线。修改其他模型的窗口、连接和密钥不会切换正在运行的请求。

例如，原始窗口为 550,000，压缩比例为 62%，有效容量为 95%，没有额外的输出限制时，压缩线是 341,000，圆环的分母是 522,500。圆环约为 65.26% 时就到了这条线。工具历史上限和硬预算也可提前触发收缩。

后端按照请求所属会话保存用量和计量范围。前端可以订阅 `context_updated`、`context_activity`，再读取 `session.state` 的 `usage`。其中 `from_api` 为真表示模型计量，为假表示本地估算，旧记录没有来源时为 `null`。压缩只改变下一次发给模型的历史，原始对话仍可查看。

工具的成功、失败和审批结果保存在工具记录中。交付检查不向助手正文或后续工具消息追加验收提示，也不替换模型的简短答复、测试结论或原值格式。历史消息中的旧 verification 事件不再渲染。运行时仍在执行前检查只读范围、权限和重复提交。

历史记录视图会从会话压缩检查点生成一条只用于展示的折叠卡片，区分模型摘要、本地摘录与仅保留近期上下文，并显示收纳的旧消息数。该卡片不写入会话原文，也不会作为新消息发送给模型。执行过程中的压缩状态行会显示正在生成或最终采用摘要的模型名。

统一会话服务在接受 `run_finished` 或 `run_stopped` 终态后，通过 UI 事件总线发布 `session:turn_ended`，载荷含 `session_id`、请求对应的 `turn_id`、`reason`、`ok` 与错误摘要。请求 ID 不匹配的迟到事件和队列丢弃通知不触发该事件。

Handoff 正文由执行端按来源会话和请求 ID 暂存，每轮只接受一次。只有匹配请求成功结束，才将交接动作发送给目标窗口。停止时先标记取消，再调用运行时的停止方法，防止同步返回的结束信号误发交接。失败、取消或删除会话时丢弃正文。后台目标会话的启动钩子执行后，回执会带回注入后的消息，供前端保存历史，当前会话保持不变。

`session.invalidate` 在执行端清除指定会话或所有会话的系统提示词缓存，包括后台运行器仍在持有的会话。

`session.history` 能力提供 `message_window(session_id, before_index, limit, content_limit)`。新消息日志按位置索引重放消息引用，只查询窗口内的正文对象和附加字段，返回 `message_index`、带位置的 `message_id`、`has_more_before` 与下一页游标。带位置的 ID 能区分相同内容的重复消息，在当前转录版本内可精确寻址。旧版整块消息记录继续走兼容读取路径。该接口是有限页读取基础，现有完整会话编辑和恢复链尚未切换到分页会话模型。

在「设置 → 插件设置 → 上下文管理 → 配置」中，首项为压缩模型。默认只展开以下三项。主对话与子代理共用插件设置，模型调用可能产生额外费用。

- **压缩模型**默认跟随当前会话模型。选择服务商和模型后，待压缩的历史内容会发送至该服务商。摘要请求独立使用所选模型的协议、认证、上下文窗口和输出上限，聊天连接保持不变。
- **备用压缩模型**默认关闭。若主选模型不可用或任一分段未完成，已生成的部分全部丢弃。配置了备用模型时，从同一段历史重新分段并生成。所有候选均不可用时使用本地摘录。取消请求会终止后续尝试。
- 关闭**使用模型生成摘要**后，仅使用本地摘录，保留已选模型。选回**跟随当前会话模型**可恢复默认路由。修改选择后，下次发送按新策略校验检查点。设置预览不会发起摘要请求。

其余参数按「压缩时机与窗口」「摘要与原文保留」「工具结果处理」分组，默认收起。搜索具体参数名可展开对应分组。流水线布局由「上下文流水线」工作台维护，插件配置页不再提供文本编辑框。

「长任务工具历史压缩线」默认为 0，按自动压缩线和可用输入上限判断。设置正数后，当前任务的完整工具调用组达到指定用量时可以提前摘要。关闭此项不会丢弃已生效的摘要。压缩状态行展开后可查看触发条件。箭头两边是该步骤处理前后的历史估算量，可能包含已被上次摘要覆盖的原文。

「摘要上限」控制最终保留的长度。启用思考的摘要模型每段默认额外预留 4096 tokens 用于生成，受该模型的输出上限和剩余窗口约束。可将「摘要思考预留」设为 0 关闭。模型明确报告输出截断时，跳过同参数重试并尝试备用模型。若都未生成完整摘要，状态行显示最后一次失败的类别和本地摘录提示。已保存的旧记录没有失败类别时仍显示通用提示。

旧的 `context_pipeline` 选项和 `DRIFOX_CONTEXT_PIPELINE` 环境变量已停止生效。需要完全使用内置策略时停用会话上下文管理插件。

### 可选处理和试跑样例

在「上下文流水线」的「可加入的模块」中加入步骤，在草稿中试跑，点击「应用更改」后生效。四个附加步骤默认关闭。

- **日志与搜索结果提取**在工具入库时保存原文，保留含行号的诊断、文件路径和邻近行。使用原有的会话工具结果目录，样例仅写临时目录。存档失败时该步骤保留输入，后续步骤仍按各自规则处理。
- **重复工具结果折叠**只引用本次请求里更早的相同工具、相同成功状态、相同正文的结果。保留每个调用 ID。默认从 256 字符开始，和摘录长度、行数一样，可在「上下文瘦身」插件设置调整。
- **历史任务状态整理**依赖会话压缩。处理压缩范围内明确标注的“目标”“已确认”“决策”“待办”等行，按原摘要长度限制整理。也识别“我希望”“我决定”等句首和 Markdown 复选框。相同名称的“已完成”和“取消”会移除待办。不会为此额外请求模型。
- **敏感信息发送前检查**在生成摘要前和发送时遮蔽常见令牌、密钥与口令。桌面手动输入命中后可查看遮蔽版本或取消。规则可能漏检或误判，不检查图片、音频和二进制文件，不清理本地历史、日志或工具结果存档。

保持配置和原文不变时，追加消息不会让折叠和遮蔽回头改写之前的发送结果。启停步骤、调整规则、编辑旧消息或重新生成摘要都可能改变前缀。实际缓存命中由模型服务决定。

自定义处理层可以声明以下可选属性。仅在明确声明试跑安全时提供样例，请使用虚构数据。

~~~python
preview_safe = True
preview_sample = "一段能触发本步骤的文本"
default_enabled = False
~~~

纯文本在入库阶段按工具结果处理，在发送前按用户消息处理。多条消息可直接提供字典，或定义方法按阶段生成。

~~~python
def preview_sample(self, stage):
    return {
        "system": "核对测试报告",
        "messages": [{"role": "tool", "name": "run_tests", "tool_call_id": "example", "content": "ERROR demo"}],
        "context_limit": 8192,
    }
~~~

界面默认跟随选中的步骤，也可锁定一个样例试跑整个阶段。插件声明的窗口只用于试跑。无样例时使用系统样例，生成失败时页面提示并回退。试跑仍依次检查每一步的触发条件，无法保证在任何自定义阈值下都触发。

`pipeline_phase` 只决定新加入步骤的建议位置（-1 前置、0 常规、1 后置）。拖拽和上下箭头可以跨组排序，试跑与应用均遵循手动顺序。日志提取保存本步收到的内容，建议放在截断、落盘之前。任务整理需要先有压缩摘要。重复折叠放在压缩前时仅引用同组工具结果。启用敏感信息检查后，即使把它排到历史压缩之后，生成摘要前仍会额外检查一次。声明 `requires_history = True` 的步骤依赖活动的历史压缩层。`snapshot_key()` 可返回与输出有关的可哈希配置值，供发送和用量缓存判定使用。

### 缓存命中统计与排查

新消息的 `token_usage.cache_reported` 标明服务商是否返回了缓存读取量。明确返回 0 计作未命中，缺失时显示「未上报」。这部分输入保留在总用量中，计算命中率时只汇总有缓存明细的请求。旧记录没有此标记，沿用原有解释。Anthropic 通道换算后的输入已经包含缓存读写量，`input_includes_cache_write` 标记缓存写入量已计入输入。

支持请求观察的通道在同一进程内按会话对比最近两次有用量回执的请求。可在 `token_usage.cache_prefix` 或 `[PromptCache]` 日志中查看变化。`append` 表示只追加内容，`route`、`tools`、`system`、`history` 分别标记模型或服务配置、工具、系统指令、历史内容的变化。`first` 表示本次没有比较基准，`partial` 表示超过了 4096 条历史的比较上限。指纹只在进程内保留，诊断字段不含提示词正文和认证信息。前缀一致也可能因服务端缓存状态而未命中。

Anthropic 官方 API 和 Claude 订阅直连 `api.anthropic.com` 时，默认使用 5 分钟提示缓存。工具定义、系统提示和当前输入末尾分别设置断点。另一个断点优先保留上一条 user 消息的末块，包括工具结果。兼容端点沿用原有策略，显式关闭「提示缓存」后不发断点。

排查时先看 `token_usage.cache_prefix.breakpoints`。它记录 Anthropic 最后一次实际发送的显式断点数，0 表示未发送断点（例如端点拒绝后降级重试）。超过 4096 条历史时省略这个字段。`change` 中的 `thinking` 表示思考配置或强度发生变化。再对照 `interval_s`、`cache_read` 和 `cache_write_5m`，判断是否间隔过长、输入有变化，或本次新增内容较多。首轮写入和后续读取分开计数。断点可匹配的范围、最短前缀和有效期见 [Anthropic 提示缓存说明](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)。

SQLite 用量统计升级到第 3 版时，首次读取个人信息页会在后台根据本机会话重算。会话保存、删除时在同一事务登记变更，下次读取时核对尚未处理的记录。回填失败会保留已提交的结果，重新打开页面可重试。

## 热更新与失败恢复

宿主按插件名和组件类型重载。修改同一组件目录中的多个模块时，加载器在临时注册表中导入并执行所有入口，全部成功后一次替换该组件的注册项。任一模块导入或注册失败，宿主返回该组件的失败状态，原有注册对象继续可用。插件自行启动的线程、文件写入等外部副作用由插件负责清理。UI 加载器的失败状态也会返回给宿主。

上下文策略与预算解析器分别清理各自的注册项。修改清单会刷新该插件的全部现存组件，并卸载已经删除的组件。安装或移除同名用户插件时，宿主按系统、Claude、用户三个来源和用户覆盖设置重新选择生效版本。

运行 `pytest tests/perf/test_plugin_reload_real.py -q -rP` 可分别测量单工具文件和清单更新。每组 25 轮，输出宿主收到变更后的 P50、P95、Qt 事件回调最大延迟和实际模块加载次数。

## 会话消息的即时提交

SQLite 引擎实现 `SessionStreamCapability.append_stream_part(session_id, field, piece, model, config)`。先提交用户消息，再按接收顺序追加 `content` 和 `reasoning_content` 片段。完整回复与工具迭代通过原有 `save` 入口提交。仅在事务完成后返回成功。日志引擎关窗时不再保存整个窗口快照，未实现此能力的存储插件继续使用原调度。

插件应通过 `get_session_storage()` 读取当前状态，导出使用 `get_full_messages`。新库的 `sessions.messages` 是版本指针。不可变消息对象和替换区间分别追加到 `session_message_objects`、`session_message_events`，当前版本尚未结束的回复从 `session_stream_parts` 拼接。删除或撤销会重新计算当前下标，禁止将 `_x_idx` 当作跨版本消息 ID。永久删除会话会级联清理日志。

旧会话首次保存时在一个事务中记录原版本和变更，失败则回滚。降级前请先导出会话或使用升级前的完整备份，旧程序无法解码新版指针。已提交的历史编辑在删除整个会话前保留，数据库大小随事件数增长。


子代理也使用插件命名空间内的 SQLite 追加日志。agent_turns.checkpoint 保留旧库基线，agent_checkpoints 只追加消息列表发生变化的区间及输入游标。历史读取按版本重放，撤销式编辑、中间删除和追问游标都共用此版本序列。每个流式文本/推理片段写入 agent_stream_parts 并以 FULL 同步立即提交，完整检查点成功后旧片段不再作为当前历史回复。崩溃或断流时，最近一次尝试的残缺片段通过线程历史接口单独返回，不会误发给模型。任务日志由 agent_events 追加，任务表只保留状态和摘要。相同检查点、状态或任务快照不更新行和 updated_at。旧任务表中的 JSON 日志继续可读。

## 8. 相关文件

| 文件 | 职责 |
|---|---|
| `plugins/session_backend/contracts/dialogue_engine.py` | `EngineFactory` Protocol + `ClassEngineFactory` + `ENGINE_SLOT_UI` |
| `plugins/session_backend/registries/engine_registry.py` | `EngineRegistry` + `create_engine_for_slot`（含 isinstance 安全网） |
| `plugins/extension_host/loaders/runtime_component_loader.py` | `_make_engine_loader` + `ensure_engine_watcher`（五类运行时组件统一入口） |
| `plugins/extension_host/builtin_reloaders.py` | `_reload_engines`（删除/更新路径） |
| `plugins/session_backend/core/engines/ui/engine.py` | 内置 `ChatEngine`（替换类的基类） |
| `plugins/session_backend/core/conversation/backend.py` | `ChatBackend._deferred_create_engines`（工厂化创建点） |
| `plugins/foundation/utils/config.py` | 引擎槽位相关 `ConfigItem` 预留（当前无选择 UI，见 §7） |
| `drifox-zero/drifox_zero/kernel.py` | `KNOWN_COMPONENTS` / `COMPONENT_ORDER` 含 `engines` 登记 |
| `plugins/session_backend/contracts/engine_host.py` | `EngineHost` Protocol（`ctx["services"]` 19 键的语义锚点，含 `conversation_stack` / `get_provider_config`） |
| `plugins/session_backend/contracts/conversation_stack.py` | `ConversationStackFactory` Protocol（`create_core` / `create_executor`） |
| `plugins/qt_frontend/main_widget.py` | `_build_ui_services()` 注入 services dict（含 `conversation_stack` 入口） |
| `tests/plugins/test_e2e_engine_plugin.py` | 端到端测试（扫描/替换/安全网/卸载） |
| `tests/plugins/test_engine_registry.py` | 注册表单测（register/unregister/create_engine_for_slot） |
| `tests/plugins/test_engine_host_contract.py` | `EngineHost` 契约守卫（含 `conversation_stack` 服务满足 `ConversationStackFactory`） |
| `tests/plugins/test_conversation_stack_contract.py` | `ConversationStackFactory` 契约单测（防签名漂移） |

## 运行时观测

运行时插件通过 `runtime.register` 注册驱动。管理插件 `runtime_service` 在执行开始时绑定驱动的 `id` 和 `label`。查询键为 `session_id` 和消息的 `message_turn_id`，缺少后者时采用执行 `turn_id`。同一会话中不同轮次可以属于不同驱动。

| UI 能力 | 返回值 |
| --- | --- |
| `runtime.turn.metrics(session_id, turn_id)` | 当前或已归档的轮次快照，找不到时返回 `None` |
| `runtime.turn.describe(session_id, turn_id)` | 本轮 `runtime_id`、`runtime_label`、`status` |
| `runtime.turn.subscribe(session_id, turn_id, callback)` | 返回退订函数，运行时请求、流式用量更新、助手输出落定、权限检查、工具结果和终态触发快照推送。收到终态或插件作用域释放时自动断开 |
| `runtime.session.metrics(session_id, *, exclude_turn_id=None)` | 合并当前运行、近期缓存与通用存档，按消息轮次去重。含运行时列表、轮次、请求、累计输出、美元费用、工具、失败工具和权限检查数。可排除已经订阅的轮次 |

按需在清单中申请上述能力。流式消费者先订阅再读初始快照，按 `revision` 忽略迟到的结果。回调只应投递通知，避免阻塞推理。正文增量仍走会话事件流。示例见 [runtime-insights](../../plugins/runtime-insights/README.md)。

使用统一模型服务和标准助手、工具事件的驱动无需额外实现。`context` 中 `sends` 统计逻辑请求，`last_request_tokens` 为最后一次输入，`limit` 为上下文预算，`output_tokens` 为整轮输出，`input_is_estimate` 和 `output_is_estimate` 标记估算。`ttft_ms` 为首次有效首字延迟，`timed_tokens` 和 `generation_ms` 只累加有有效计时的请求。`evidence.results` 和 `evidence.failed` 记录工具结果与失败数，`permissions.requested` 包含自动权限检查。

流式用量是单次请求内的累计值。`request_output_tokens` 是本次请求的实测输出，已包含在本轮 `output_tokens` 中。`measured_input_tokens` 是最近一次实测输入。上下文圆环采用实测输入，自动压缩仍可使用含未发送增量的 `projected_tokens`。

单次请求可在 `usage` 中提供 `cost_usd`，明确上报的金额同时标注 `cost_reported=true`。模型层按供应商目录和缓存用量计算的金额属于估算。轮次的 `context` 和会话汇总都提供 `cost_usd`、`cost_is_estimate`、`priced_requests` 和 `unpriced_requests`。无计价请求时不显示零费用。流式快照只合并最新累计值，结算时计入一次。消息的 `token_usage.turn_cost` 保留截至该条回复的本轮累计金额，历史页脚直接取最后一条。

自有推理可在 `assistant` 事件上报 `usage`、`limit`、`ttft_ms`、`elapsed_ms`。驱动可选实现 `get_turn_metrics(session_id, turn_id)` 在收尾时补齐公共端口缺失的标准计数。迁移前已有独立存档的驱动可实现 `get_archived_turn_metrics(session_id, turn_id)`，仅在通用记录缺失时精确回读单轮，不参与会话总计。两种方法均返回上表的快照结构或 `None`，不接受驱动覆盖轮次归属、终态或传入审计原文。

`runtime_bridge` 通过 `runtime.metrics_archive` 契约保存脱敏投影，临时会话只留在有界内存缓存。存档键使用会话和轮次标识的摘要，不保存消息、参数、授权、异常正文或密钥。
