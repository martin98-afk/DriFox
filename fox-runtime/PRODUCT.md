# Fox Runtime 产品定义

## Fox 的含义

Fox 不是装饰性的狐狸形象，而是运行时的行为准则。

- **先观察**。狐狸依靠敏锐感知确认环境。Fox Runtime 先检查上下文、能力和风险，再决定是否调用模型或工具。
- **留下足迹**。狐狸经过的路径可以被追踪。每个 run、token、工具调用、审批和 artifact 都保留来源与去向。
- **选择路径**。狐狸会根据环境改变路线。Fox Runtime 可以在模型、工具、上下文 tier 和子 agent 之间选择更合适的执行路径。
- **谨慎越界**。狐狸会避开无法确认的危险。能力租约把权限限制在 agent、run、路径和时间范围内。
- **适应环境**。狐狸可以在不同环境中生存。Fox Runtime 通过 Host 和插件协议适配桌面、gateway、CLI 和后台任务。
- **独立行动，也能协作**。主 agent 和子 agent 默认边界清晰，通过任务和证据协作，避免无边界共享历史。

这组原则让 Fox Runtime 的产品特色落在系统行为上，而不是停留在品牌视觉上。

## 定位

Fox Runtime 是一个本地优先、可嵌入、可恢复的无界面智能体运行时。它统一承载模型请求、工具调用、上下文治理、权限决策、会话事件和任务编排。DriFox 桌面端、gateway、CLI、后台任务和插件都使用同一套引擎，宿主只负责提供能力与展示结果。

Fox Runtime 不以“另一个 agent loop”作为产品卖点。它的核心对象是一次可审计的智能体运行。模型、工具、上下文、审批、子任务和产物都必须挂在同一个 run lineage 上，最终可以回答任务做了什么、为什么这样做、使用了哪些权限、每段上下文来自哪里、哪些结果被丢弃以及能否从中间状态恢复。

## 解决的痛点

- 智能体循环依赖 PyQt worker，桌面、gateway 和后台任务各自复制一套执行逻辑。
- 会话、运行时、工具和 UI 状态混在一起，容易出现重复执行、消息丢失和旧 run 污染新 run。
- 工具输出持续增长，历史、工具定义和模型窗口缺少统一治理。
- 自动允许、交互审批、agent 配置和插件能力没有统一的权限决策面。
- 长任务中断后依赖进程内对象，无法可靠恢复和审计。
- 子代理和团队任务需要重复实现取消、超时、错误处理和消息回写。

## 和 pi harness 的差异

Fox Runtime 保留 pi 的核心思想，包括清晰的 agent loop、模型与工具端口、事件扩展和 transcript。差异在于 Fox 将 DriFox 已经验证的治理能力提升为引擎的一等能力。

如果只保留当前 MVP 的 loop、tools、hooks 和 transcript，它确实会像 Python 版 pi。下面四个对象必须成为 Fox Runtime 的不可替代部分，才构成真正的产品差异。

### Fox 的四个核心对象

1. **Run Lineage**。每次主任务、工具调用、子 agent、审批和恢复操作都有父子关系，形成可回放的运行谱系。
2. **Context Ledger**。上下文是带 token 来源、去向、策略和审计等级的账本，不是每轮临时拼出来的字符串。
3. **Capability Lease**。工具权限是限定在 agent、run、路径和时间窗口内的租约。子 agent 不能因为继承主 agent 就自动获得全部权限。
4. **Evidence Graph**。工具输出、文件变更、命令结果和模型结论通过 artifact 引用关联。最终答案可以回到产生它的证据和操作。

| 领域 | pi harness | Fox Runtime |
| --- | --- | --- |
| 运行入口 | 以 agent 进程为中心 | 桌面、gateway、CLI、后台任务、subagent 共用同一 run |
| 权限 | 扩展可以注册工具和 hook | 工具来源、危险等级、allow/deny/ask、审批事件统一治理 |
| 上下文 | 主要处理模型上下文和压缩 | `ingest`、`send`、`ui` 三阶段 tier cascade，可落盘工具结果并提供统计 |
| 会话 | transcript 和 session 操作 | 有序事件、幂等 run、取消和超时结果、恢复与分支元数据 |
| 宿主 | 由 pi 宿主提供能力 | 无界面 Host 协议，PyQt 只是一个 adapter |
| 编排 | agent 与 subagent 扩展 | session、subagent、team、gateway 都是可寻址的 runtime run |

## 竞争优势

1. 同一循环覆盖所有入口，减少行为漂移和重复实现。
2. 上下文治理覆盖工具结果入库、模型发送和 UI 展示三个阶段。
3. 高权限工具具备统一的 schema、危险等级、权限和审计边界。
4. 事件和 transcript 让长任务可以观察、取消、恢复和复盘。
5. 核心没有 PyQt 和供应商 SDK 依赖，可以被插件、gateway 和测试独立使用。
6. 保留 DriFox 的插件注册表、工具别名、团队能力和 context tier cascade。
7. 子 agent 采用显式输入输出契约和 artifact 回传，减少多个 agent 之间复制整段上下文造成的成本和污染。
8. 运行时可以从任意已确认的事件边界恢复，而不是只能从最后一条聊天消息重新开始。

## 可形成壁垒的创新方向

### 证据优先的 transcript

工具结果不只是给模型看的文本，而是带来源、时间、工具调用 ID 和错误状态的证据。后续可以为文件、命令输出和外部消息生成 artifact 引用，让 UI 展示“结论来自哪次操作”，让恢复和复盘保持可验证。

### 声明式工具调度

同一条模型回复中的工具默认并发执行，包括命令、文件读写和外部插件。确有先后依赖的请求应分轮发出。DriFox 主会话按实际目标为同一路径的读写和声明 ordered_calls 的同名工具排队，每次调用独立审批。完成事件实时投递，历史与下一轮模型输入均按原始调用顺序配对。

### 可恢复的审批

`ask` 不应只是一次性拒绝。运行时应把审批请求写入事件日志，暂停当前 run，用户或 gateway 回复后从同一个 run 恢复，避免重新发送整轮模型请求。

### 预算感知的能力面

工具 schema 本身占用上下文预算。runtime 可以根据当前任务、权限和预算动态选择工具集合，并在事件中解释为什么某个工具被隐藏。这样工具越多，智能体不必越迟钝。

### 可回放的运行谱系

运行事件不是日志装饰，而是状态转换记录。模型请求、hook 决策、工具参数、权限结果、上下文投影和 artifact 写入都带 `run_id`、`parent_id` 和顺序号。恢复时从最后一个完整边界继续，调试时可以重放同一段决策链。

### 多智能体证据协作

多智能体的默认协作单位不是共享聊天历史，而是任务、能力租约和 artifact。主 agent 把明确的输入交给子 agent，子 agent 返回结构化结果和证据引用。只有声明过的上下文才会跨 agent 传递，避免隐式历史泄漏。

## 上下文审计设计

上下文流水线不再只返回新的消息列表，而是返回 `ContextProjection`。它包含投影消息和 `TokenLedger`。

- `TokenLedger.routes` 记录原始上下文如何经过每个 tier 变成投影上下文。
- `TokenLedger.request_routes` 记录投影上下文和工具 schema 如何进入最终模型请求。
- 每个 destination token 必须恰好被一条 route 覆盖，删除的 token 也保留 dropped route。
- `ContextProjection.steps` 可以携带每个 tier 的 ledger，最终 ledger 负责校验完整请求。
- route 必须标注 `policy_id`、阶段、转换类型、来源和审计等级。
- `exact` 只允许使用实际模型 tokenizer 的 token 序列。
- `derived` 表示插件提供了来源关系，但没有逐 token 保持同一 token。
- `opaque` 表示兼容旧插件的变换，来源会明确标记为 legacy transform。
- `estimated` 表示使用了启发式 token 估算，不能被 UI 伪装成精确用量。

旧插件只返回 `list[Message]` 时仍然可以运行。runtime 会自动生成兼容 ledger，并把审计等级降级。新插件可以返回带精确 ledger 的 `ContextProjection`，不需要改变旧 tier 的 apply 签名。

这套设计把“插件兼容”与“审计可信度”分开。插件可以继续工作，但任何黑盒行为都会在审计结果中显式暴露，不能悄悄混入精确链路。

## 当前基础设施

- `AgentEngine` 和 `AgentSession`
- `FoxRuntimeHost` / `DriFoxHost`，统一装配桌面、gateway 和 CLI
- `ModelPort`、`ToolRegistry`、`PermissionPort`、`ContextPort`
- 结构化 `EngineEvent` 和 `RunResult`
- 内存与 JSONL transcript store
- 取消、超时、工具错误、权限拒绝和最大步数守卫
- DriFox `EngineSession` 与 `ContextPipeline` adapter
- `ApprovalBroker` 提供同一 run 内可恢复的 `ask` 审批
- `CapabilityLease` 限定 agent、run、工具集合和有效期
- `EvidenceGraph` 记录工具、运行和结论之间的证据关系
- `RuntimePluginHost` 提供带 owner 的工具、context stage 和 hook 安装卸载

独立宿主可用 `ToolSpec.execution_mode="sequential"` 声明需要独占执行的工具，前后两组调用各自并行。预算感知工具选择和完整 artifact 持久化仍属于后续增强，端口边界已经固定。

