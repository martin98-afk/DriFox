# benchmarks/harness — 跨 harness 同题跑分

同一题单、同一 prompt、同一判分器，只换 harness，用来回答「同一模型下，不同 agent harness 的完成率差多少」。

长期运行、压缩质量与交接验收见 [可靠性测试说明](RELIABILITY.md)。

## 长工具任务的请求量与耗时

运行以下命令可在临时工作区对照关闭和开启提前摘要的两次 CLI 任务。运行第二条时需在测试环境提供 tiktoken。

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m benchmarks.harness.tool_history --rounds 128 --limits 0 65536
QT_QPA_PLATFORM=offscreen .venv/bin/python -m benchmarks.harness.tool_history --rounds 128 --limits 65536 0 --encoding o200k_base
```

两组都实际读取 128 个文件、持久化会话、发送 129 次主请求，另计摘要请求。每轮检查首个文件的证据、当前任务、最新结果和工具调用配对，最后检查完整的工具执行序列。模型和摘要由本机回环服务模拟。计时包含 CLI 启动，不能据此估算线上推理时长。指定编码时只统计请求及模型回答的紧凑 JSON，包含摘要开销，省略 SSE 封装，不代表供应商计费量。真实模型应另外核对结果正确性、请求次数、累计输入输出和端到端时间。

系统上下文插件的 `codex_tool_history_tokens` 默认为 65536。它只统计当前任务尚未摘要的工具调用组。至少留下最近三个完整组，并按 `codex_recent_tokens` 尽量保留更多。可替换部分达到半个预算后才更新摘要，保留当前输入和固定规则。提前摘要会重建部分缓存前缀，也可能遗漏早期细节。开启模型摘要时沿用原有模型和备用模型配置，会增加请求。关闭模型摘要则只做本地摘录。将工具历史压缩线设为 0 可停止新的提前摘要，既有检查点仍会重放，窗口预算继续生效。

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
- **HanaAgent 无 headless 入口**：`%LOCALAPPDATA%\Programs\HanaAgent` 只有 Electron GUI，不能脚本化跑题。
- **并发**：多 harness 同时跑会拉高单题耗时（API 限流 + 本机 CPU），通过率不受影响，延迟数字只在同批次内可比。
- **题集天花板**：Exercism practice 难度中低，强 harness 容易接近满分，区分度不足；要真实能力定位需 SWE-bench Verified / Terminal-Bench，两者判分强依赖 Linux 容器，本机未装 Docker 时无法跑。
