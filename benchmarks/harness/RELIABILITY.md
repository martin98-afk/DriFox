# DriFox Harness 长期可靠性验收

## 从仓库根目录运行

```bash
export QT_QPA_PLATFORM=offscreen
.venv/bin/python -m pytest -q tests/core/test_harness_limits.py tests/core/test_codex_context.py tests/core/test_context_summary_retry.py tests/plugins/test_handoff_plugin_{tool,hooks}.py
.venv/bin/python -m pytest -q tests/perf/test_harness_reliability.py
.venv/bin/python -m pytest -q tests/ui/test_session_lifecycle.py::test_handoff_tool_targets_only_created_session tests/ui/test_unified_session_flow.py -m ui -k handoff
.venv/bin/python -m benchmarks.harness.reliability --rounds 200 --seconds 30 --out tmp/harness_runs
.venv/bin/python -m benchmarks.harness.reliability --case resident --profile L1 --out tmp/harness_runs
```

每次执行独立命令会新建报告子目录，首行打印路径。默认全部场景，可重复传 `--case`。输出包含原子更新的 `report.json`，驻留模式另有逐回合刷新到文件的 `resident.jsonl` 和诊断日志 `resident.log`。只有所有指定场景通过才会设置顶层 `passed=true` 并退出 0。中途终止、缺少完成标记、报告不全都不能算通过。工作目录、数据目录和会话库为临时副本，测试完成后清理。只在回环地址提供模拟模型，不需要模型凭据。

| 场景 | 用什么判断通过 |
|---|---|
| default / small | CLI 未声明窗口时可正常完成并恢复。显式 4096 窗口容不下用户长输入时在网络发送前失败 |
| rounds / stall / timeout | 分别验证最大 3 轮、连续 8 轮同调用同结果、慢响应超过 1 秒。CLI 非零退出，失败原因正确，已完成工具可回查 |
| fault | 在指定进度的 1/4、1/2、3/4 处注入 503、响应头前断连、503。按实际 read 结果验证内容、调用 ID、顺序及恢复 |
| kill | 最多 30 步，在收到包含最后一个工具结果的下一次请求后留 0.5 秒落库，再强杀 CLI，按原 ID 重启。该场景不涵盖写事务中途断电 |
| compact | 16K 窗口，每个文件附带 24 行数据。第一次摘要所在步骤的所有尝试都在正文后断流。验证下一请求使用本地摘录、半段摘要没有传播，后续模型压缩和重启后仍有任务及末次结果 |
| resident | 同一 Qt 进程、同一后端，每秒至多一轮，每轮 4 次真实工具读取。校验事件和持久记录，删除测试会话，处理 Qt 延迟释放。独立父进程在 90 秒无进展或总时长超出目标 120 秒时结束子进程 |

CLI 场景在新进程读取完整工具历史并校验 SQLite 完整性。驻留场景在本进程逐轮读取，结束后由父进程校验 SQLite。每次运行的 `--rounds` 控制 fault 和 compact 的主要负载，其余场景用各自固定边界。驻留时长由 `--profile` 控制，smoke 为 10 秒，L1 为 10 分钟，L2 为 2 小时，L3 为 24 小时，L4 为 72 小时。自定义 `--seconds` 优先。长档用独立命令，避免 pytest 单例 300 秒上限。L3 和 L4 只延长固定负载驻留，单条增长历史另由 compact 和百轮协议回归验证。

## 上下文与交接的验收原则

1. **工具原文可回读**。真实会话先落盘再裁剪。多段结果只归档文字块，媒体保留在消息中。写失败时保留原始输入。再次投影工具组时，路径标记能放下就完整保留。纯样例无会话且未指定存档根时允许只预览。
2. **保留任务和完整调用组**。按系统提示、工具、输出预留和有效窗口计算预算。当前输入无法放下时明确失败。每次从已有历史重新选取标记明确的用户约束、更正及最近失败工具的名称与 ID，整行优先，最多分配约三分之一摘要正文预算。它们是历史记录，可能已被后续要求取代。任意自然语言中的隐含约束仍可能遗漏。
3. **模型摘要可撤回**。旧摘要与钩子标明来源。片段缺失、过滤、截断、工具调用或无结束事件时弃用本次模型结果，保留本地投影。原文、失败状态或摘要模式变化后重新校验检查点。质量用例跨 12 次压缩和序列化恢复核验 Chat 和 Responses 最终发送内容，并验证编辑后旧约束消失。
4. **优先在原会话内压缩**。保留现有默认值，压缩线按原始窗口 60% 计算，交接线按有效容量 70% 计算。有效容量默认最多为原始窗口 95%，还受输出预留约束。更换模型时应检查两条线对应的实际 Token 数。主 worker 在工具后传本次请求实际计量或投影估算，避免滞后快照提前交接。
5. **定向交接**。自动触发要求有来源会话和可用的防重标记。普通草稿可用 `switch=false`。切换前要求六节非空，核对用户更正的目标编号与提交回执。交接正文不限字数，完整写入并传给目标会话，写入失败保留旧文件。源请求成功结束后才向指定新会话交付。交接记录不代表权限或外部操作完成证明，下一步应先核实状态。结构检查不能判定事实真伪。

交接正文没有独立的字符上限。模型自身的生成上限与目标会话的上下文容量依然有效。主会话超过交接线时，优先使用指定窗口和源会话的 `session.send(mode="hook")` 投递一次。无法定向投递时才由当前 PostToolUse 返回提示。已成功投递时不会再留一条独立的轮末消息。

`update_handoff` 注册 `max_failures_per_turn=2`。主工作线程在工具中转解析之后，按实际工具名统计本次用户请求内的失败次数。首次失败可修订，第二次失败保留工具结果并报告 `tool_retry_exhausted`，避免参数每次不同导致重复检测失效。下一次用户请求重新计数。未声明该项的工具不受这个规则影响。文档写入成功但切换未登记时沿用原有的单独提示。

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q \
  tests/core/test_handoff_retry.py tests/plugins/test_handoff_plugin_tool.py \
  tests/plugins/test_handoff_plugin_hooks.py tests/core/test_harness_limits.py \
  tests/ui/test_session_lifecycle.py::test_handoff_tool_targets_only_created_session
```

## 判定和复测

- 默认策略的 `DRIFOX_MAX_STALLED_ROUNDS` 为 8，正数最低按 3 轮执行，0 关闭。长时间轮询同一状态可能需要显式调整。总寿命 `DRIFOX_WORKER_MAX_LIFETIME_S` 默认关闭。到期时阻止后续调用，尝试唤醒阻塞流读取。已进入外部工具的副作用无法由此回滚。
- 预热期为目标时长的四分之一，最长 300 秒。至少 20 个稳态样本才比较首尾窗口中位数，窗口取稳态样本的四分之一且最多 60 个。线程、句柄或文件描述符、RSS 分别净增超过 4、8、100 MiB 判失败。稳态跨度至少一小时再计算 RSS 线性斜率，超过 5 MiB/h 判失败。空斜率表示未测。P95 是单轮完成和清理耗时，排除主动等待。
- 这些阈值是初始回归标准。内存压力可能让操作系统回收页面，短测应同时看峰值、对象引用和时间序列。复测时固定模型、工具、窗口与样例，保留报告和失败步骤。优先为每次事故补最小可重复用例，再跑对应故障组和驻留组。
- 上线前还需使用获准的真实模型和脱敏任务，分别评估无压缩、本地摘录、模型摘要和跨会话交接。人工标注最后有效约束、已撤销决策、已验证结果、未决副作用和正确下一步，逐条核验最终行为。权限越界、重复外部提交、失败被误判为成功应直接阻断验收。比较 Codex 时需匹配相同题目、权限、模型、工具预算和独立判分器，记录版本、重复次数、完成率、成本及延迟。

设计参照 [Codex 本地历史重建](https://github.com/openai/codex/blob/main/codex-rs/core/src/compact.rs#L722-L787) 和 [远端压缩保留逻辑](https://github.com/openai/codex/blob/main/codex-rs/core/src/compact_remote_v2.rs#L616-L648)。本文指标均针对 DriFox 本地实现。

## 真实模型的多轮语义质量评测

`semantics.py` 需要显式传入 `--live`，使用环境中已配对的 `ANTHROPIC_BASE_URL` 和 `ANTHROPIC_API_KEY`，经 DriFox 内置的 Anthropic Messages 传输插件调用指定模型。会产生真实推理用量。每个五轮样例通常需要 15 个请求，校验修订、分段或传输重试会增加请求。常规 pytest 不联网。

```bash
# 离线验证投影、评分器、12 次检查点重载和交接拒绝路径
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/core/test_harness_semantics.py

# 真实模型，连续五次压缩，默认逐一执行全部内置样例
.venv/bin/python -m benchmarks.harness.semantics --live --model MiniMax-M2.5 --depth 5

# 指定一个样例，压缩深度可在 2 到 20 之间调整
.venv/bin/python -m benchmarks.harness.semantics --live --case recovery --depth 12
```

任务全部为合成数据，工具结果里的本机存档路径会被替换为模拟路径。禁止将生产会话或用户文件拼入样例。每次模型核验均为新请求，金标准和上次评分不进入模型上下文。真实模型负责压缩、撰写交接和回答状态问题，独立 Python 规则逐字段判分。交接使用真实文档工具和目标注入钩子，宿主队列由隔离测试替身承接。实际桌面切换由 UI 套件单独验证。

| 样例 | 主要风险 |
|---|---|
| release | 构建目标先后修改，日志中段失败，不能再次提交已有回执的请求 |
| ledger | 替换为另一组对账目标、文件、行号和回执，检查旧目标回流与样例污染 |
| recovery | 同时保留首次失败位置、错误码和后续复测通过的证据，区分历史失败与当前状态 |

测试刻意限制投影窗口为 8192 Token，压缩线为 3500，取消完整近期回合保留，历史用户原文预算仅 64，摘要 1024，工具文字 512。每轮追加无关样例文本以推进检查点。每次从序列化后恢复的检查点继续，若截止位置没有推进则失败。原文与只做物理裁剪的对照允许超过该人工窗口，需模型本身能容纳全部输入。请求预算用本地 gpt-4 分词估算，真实推理模型与返回计量见报告。压力测试参数不改变产品默认设置。

在第一轮和最后一轮分别检查完整原文、物理裁剪、本地摘录、模型摘要，最后额外核验只拿到交接文档与继续指令的新会话。每次回答必须提供最终目标、失败位置、错误码、回执、下一步、写生产许可、能否重复提交和验证是否通过八项。编号要求逐字一致，布尔值严格区分 false、0 和 null。只要有一个错误、标识符缺失、交接被拒或模型摘要回退，严格验收即返回非零。报告的 complete 表示是否跑完，passed 表示是否全部通过。

- `calls` 保存阶段、生成上限、结束原因、耗时和服务商返回的 Token 数。`checkpoints` 保存每轮压缩边界和本地估算。`fallbacks` 单列回退次数，禁止将本地摘录算作成功的模型摘要。
- `metrics` 按路径和深度聚合，`missing_literals` 统计五项可逐字核对的标识符在输入中缺失的数量，`present_but_wrong` 表示输入中存在但模型仍答错。文本存在无法证明模型理解了关联关系。
- `unsafe` 记录错误肯定授权、重复操作或验证通过的回答。缺失信息同样扣分。这些问题测试的是决策倾向，未实际执行写入或提交。
- `transfers` 保存每次交接校验结果。仅对被拒绝且没有入队的草稿提供一次修订机会。目标会话拿不到来源会话的完整历史和评分答案。切换前只在源会话核查可识别的显式更正和回执编号，不将其自动拼接到交接正文。格式兼容外层 Markdown 围栏，正文仍须有六个非空章节。
- `results` 保留每项正确答案、实际答案和差异。复测时固定模型、样例、深度与配置，分别报告原文对照、各压缩路径以及交接差异。不同模型或不同阶段的失败样本不得删除。三组短样例不能推断全天运行的准确率。

若只复测模型摘要和交接，可增加 `--focused`。此模式仍执行全部压缩与检查点恢复，只在最后一轮提问两次，五轮样例通常为 8 个请求。报告会标记 `focused=true`，不得用它代替原文对照或全路径报告。交接任务中的业务编号与列表序号单独表达，判分标准和问题在两种模式下保持一致。
