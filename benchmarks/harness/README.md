# benchmarks/harness — 跨 harness 同题跑分

[六端通用难题实测](FRONTIER.md)比较 Fox Runtime、HanaAgent、Codex、Pi、DSH、Claude Code 使用 DeepSeek V4.1 Flash 完成 12 道非编程难题的表现。分别列出首次交付、一次复核、相同请求次数内全对的题数，以及包含中断和重测的成本。[逐请求回执和交付文件](frontier-six-20261228.jsonl) · [离线复核与实测入口](frontier.py)

[Fox 与 Pi 的通用助理实测](GENERAL_SCENARIOS.md)覆盖 20 种非编程场景，按整题正确率、用户轮数、模型请求数、累计耗时和 token 比较，另列双方都正确的样本及各请求次数内完成的题数。

[Fox 并行工具与通用任务复测](FOX_GUIDANCE.md)包含两条独立线路的结果、所有交付和不完整回执，提供通用任务、离线重判和联网复测入口。

[Fox 交付与编辑改前改后对照](FOX_DELIVERY.md)比较同一模型的验收得分、模型请求次数、端到端耗时和 token，并单列文本编辑及普通对话。

[六端长推理与多轮交付实测](LONG_RUNTIME.md)加入 Pi、DSH、Claude Code，列出五题验收得分、各次交付的变化，以及六端都答对的四题用了多少轮。

[Fox Runtime、HanaAgent 与 Codex 的 DeepSeek V4.1 Flash 实测](CROSS_RUNTIME.md)用五道多文件难题比较整题全对率、160 项隐藏验收、端到端耗时和逐请求 token，另附可离线复核的交付物。

[同一模型下的四种会话模式](TEAM_MODES.md)比较单会话、多子会话、独立线程和智能体团队的真实桌面耗时、用量和交付正确性。

[四种会话模式的进阶评测](CHALLENGES.md)放开拆题，比较多文件工程任务的逐版隐藏得分、协作过程和交付开销。

同一题单、同一 prompt、同一判分器，只换 harness，用来回答「同一模型下，不同 agent harness 的完成率差多少」。

[Fox 六项策略与自我优化实测](FOX_ADAPTIVE.md)包含隔离桌面验证、OpenCode 真实模型的同题比较和连续学习记录。

[Fox 四项能力与内置运行时对比](FOX_GOVERNANCE.md)记录 OpenCode 同模型实测、上下文账本开销与续聊验证。[接入初期的基线](AGENT_RUNTIMES.md)保留原始同题回放和故障恢复结果。

[工具分发与参数纠错](DISPATCH_COST.md)记录流式调用、截断写入、缺参补读的整轮对照和微基准。

[文件编辑与失败恢复基准](EDIT_RECOVERY.md)提供七个编辑场景、三模型配对、逐字节验收和本地性能对照。

[文件任务实测与逐题用量](FILE_TASKS.md)记录两个模型、七项文件任务的耗时、回复验收及工具基准。

同一模型在不同 DriFox 版本上的真实耗时、用量和严格完成率见[单任务配对测试](TASK_SPEED.md)。长期运行、压缩质量与交接验收见[可靠性测试说明](RELIABILITY.md)。

两个 MiniMax 模型的小文件任务逐题数据见[冷启动实测](EXPLICIT_READS.md)，包含格式错误、请求上限和变慢的样本。

[工具检索和请求量对照](TOOL_DISCOVERY.md)记录了大目录检索的一致性检查、预读边界和七项离线任务的请求量。

[文件工具与注册表基准](TOOL_PATHS.md)记录了分页、搜索、工具投影和整轮回放的对照数据。

[多符号读取与多词检索](SYMBOL_SEARCH.md)给出按名预读、同名纠错、稀疏及密集命中对照，也说明了真实模型测试的限制。

[MCP 路由与精确查询](MCP_DISPATCH.md)记录目录刷新开销、重名保护、按名查找和七题回放的逐轮用量。

[固定版本的工具快照对照](TOOL_SNAPSHOT_COST.md)包含逐题请求量、缓存失效条件、首次与重复读取耗时，以及隔离的 OpenCode CLI 测试方式。

## 固定题的请求次数和用量

`efficiency.py` 在隔离的工作目录跑一次完整的 `run_oneshot`，计时不含初始化 Qt 与后端。默认使用本机回放模型，根据实际收到的工具结果推进，验证回答、工具调用配对、关键证据和文件内容。回放不访问模型供应商，token 数保持为空。用以下命令复测。

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/perf/test_harness_efficiency.py
.venv/bin/python -m benchmarks.harness.efficiency search
```

可选题目为 `answer`、`read`、`parallel`、`compare`、`symbols`、`search`、`edit`。提供 `ANTHROPIC_BASE_URL` 和 `ANTHROPIC_API_KEY` 后，显式加 `--live --model 模型名` 才会产生模型费用。只在受信任的源码和内置插件下运行。默认不发送工作目录原路径，目录中只有合成文件和应用自动生成的项目配置。拒绝命令与题目以外的写入。

用 `--opencode-free deepseek-v4.1-flash-free --max-requests 3` 可单独测试 OpenCode 的 Chat Completions 接口。仅接受以 `-free` 结尾的模型 ID。设置 `OPENCODE_API_KEY` 时使用官方推理接口，否则尝试匿名 Zen 接口。请先核对[官方模型与价格](https://opencode.ai/docs/console/models/)，免费路由的可用性和限额会变化。脚本不读取本机应用凭据，不降级到付费模型。直接 HTTP 测试的 `requests` 包含失败请求，`rounds` 只记录已解析的响应。每题请求上限默认为 7，可用 `--max-requests` 降低。

`--live` 模式通过本机回环服务把工具和消息转换为非流式 Anthropic Messages 请求。每轮的 `system` 和 `tools` 为字符数，`input` 和 `output` 为接口用量，`cached` 已计入输入。按所有轮次输入和输出之和统计用量，不按价格折算。`passed` 去除界面的计划和追问标签后核对答案，`strict_passed` 同时要求原始回答符合格式。两版都通过同一判分标准才比较成功任务耗时。请将回放、付费回环和原生流式三类数据分开报告。

## 长工具任务的请求量与耗时

运行以下命令可在临时工作区对照关闭和开启提前摘要的两次 CLI 任务。运行第二条时需在测试环境提供 tiktoken。

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m benchmarks.harness.tool_history --rounds 128 --limits 0 65536
QT_QPA_PLATFORM=offscreen .venv/bin/python -m benchmarks.harness.tool_history --rounds 128 --limits 65536 0 --encoding o200k_base
```

两组都实际读取 128 个文件、持久化会话、发送 129 次主请求，另计摘要请求。每轮检查首个文件的证据、当前任务、最新结果和工具调用配对，最后检查完整的工具执行序列。模型和摘要由本机回环服务模拟。计时包含 CLI 启动，不能据此估算线上推理时长。指定编码时只统计请求及模型回答的紧凑 JSON，包含摘要开销，省略 SSE 封装，不代表供应商计费量。真实模型应另外核对结果正确性、请求次数、累计输入输出和端到端时间。

系统上下文插件的 `codex_tool_history_tokens` 默认为 0，按窗口预算压缩。基准显式传入 65536 时启用提前摘要，统计当前任务尚未摘要的工具调用组。至少留下最近三个完整组，并按 `codex_recent_tokens` 尽量保留更多。可替换部分达到半个预算后才更新摘要，保留当前输入和固定规则。提前摘要会重建部分缓存前缀，也可能遗漏早期细节。开启模型摘要时沿用原有模型和备用模型配置，会增加请求。改回 0 后停止新的提前摘要，既有检查点仍会重放。

## 数据与判分

- 题源：Exercism `exercises/practice`（本地 `tmp/exercism-python`，143 题，筛出有测试、无第三方依赖、测试数 ≥3 的 55 题）
- 判分：题目自带 pytest，只认进程退出码；测试文件跑前跑后比 sha256，被改动即记 `tests_touched` 并判 FAIL
- 每题独立副本，跑完保留现场；不读模型自述，不信任模型「已通过」的声明

## 接入方式

| harness | 入口 | 关键配置 |
|---|---|---|
| DriFox | `python cli.py chat -z --json -w <dir>` | 无头 QApplication，`bash`/`read`/`write` 工具可用；`permission_approval_requested` 一律 deny |
| aider 0.86.2 | `aider --message ... --no-stream` | 需 `git init`；`--map-tokens 0` 关 repo-map |
| codex 0.177.1 | `codex exec -C <dir> -s danger-full-access` | `wire_api = "responses"`（0.177 起不再支持 `chat`）；独立 `CODEX_HOME` |
| dsh 0.2.1-rc.2 | `dsh headless --patch <yaml> --json` | provider 必须有 `api: openai-completions`；`agent-default-model` 被 profile 层覆盖，必须走 `--patch` |

OpenCode 网关（`https://opencode.ai/zen/go/v1`）强制 `x-opencode-session: <uuid>`，缺失直接 400。没有内置该头的 harness（aider/codex/dsh）统一指向本地代理 `tmp/oc_proxy.py`，由代理注入鉴权与头部：

```bash
OC_KEY=... uv run python tmp/oc_proxy.py --port 8799
```

## 跑分

```bash
# 单 harness
uv run python benchmarks/harness/run_harness.py --harness drifox --limit 12 --provider "OpenCode Go"
uv run python benchmarks/harness/run_harness.py --harness aider  --limit 12
uv run python benchmarks/harness/run_harness.py --harness codex  --limit 12
uv run python benchmarks/harness/run_harness.py --harness dsh    --limit 12

# 汇总（题集对比 + 同题交集 + 按测试数分桶）
uv run python benchmarks/harness/report.py --glob "tmp/harness_runs/*exercism*" --out tmp/harness_runs/report.md
```

结果落 `tmp/harness_runs/<harness>_exercism_<时间戳>_<tag>/`：`results.jsonl`（逐题）、`summary.json`、每题工作副本。

## 已知坑

- **opencode CLI 本机不可用**：1.19.6 在 init 后 `EISDIR: illegal operation on a directory, fstat`；1.18.8 改为 `FileSystem.open (...\log\opencode.log)` 失败。`--pure`、干净 `XDG_*` 目录同样复现，与本仓库代码无关，无法接入。
- **HanaAgent 入口因安装包而异**。早期 Windows 测试在 `%LOCALAPPDATA%\Programs\HanaAgent` 只找到 Electron GUI。macOS 1.6.74-beta 可使用独立的 `hana-server`，见[三端入口](cross_clients.py)。
- **并发**：多 harness 同时跑会拉高单题耗时（API 限流 + 本机 CPU），通过率不受影响，延迟数字只在同批次内可比。
- **题集天花板**：Exercism practice 难度中低，强 harness 容易接近满分，区分度不足；要真实能力定位需 SWE-bench Verified / Terminal-Bench，两者判分强依赖 Linux 容器，本机未装 Docker 时无法跑。
