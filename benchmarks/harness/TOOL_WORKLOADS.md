# 工具执行与模型请求配对复测

2026-12-27，macOS arm64，Python 3.14.6。[原始记录](tool-workloads-20261227.jsonl)保存各进程的中位数、逐题请求量、调用顺序与对照文件清单。

## 两步工具发现

用实际工具注册表、转发解析和执行器查询销售额，再将第一步的真实结果传给销售报告工具。两版都得到 `合计 173`，都逐项核对了参数定义。A 版需要两次 `tool_search` 和一次选择模型请求。B 版首屏已有两项完整参数，只需一次 `tool_search`，没有发起选择请求。选择模型使用本地预设回复。本例候选明确且参数短，候选接近、上轮失败和大参数场景仍可触发进一步选择或查询。

## 工具执行

两版均预热一次，每个进程测 9 次，按 AB、BA、AB 顺序启动 3 对独立进程。表中为 3 个进程中位数的中位数，单位毫秒。每次测量都校验结果。

| 负载 | A | B | 耗时降幅 |
| --- | ---: | ---: | ---: |
| 批量读取 96 个文件并核对顺序 | 66.5971 | 62.4830 | 6.2% |
| 从 1,000 项注册表投影单个工具 | 0.0237 | 0.0004 | 98.3% |
| 50,000 个枚举值取第 2 页 | 4.4363 | 0.0159 | 99.6% |
| 字面量 `target` | 13.0235 | 11.2386 | 13.7% |
| 正则 `^def target\(` | 43.5092 | 10.4782 | 75.9% |
| 正则 `^\s*def target\w*\(` | 47.5796 | 11.0836 | 76.7% |

投影每次连续运行 200 遍后换算为单次用时。检索在 256 个各有 800 行背景文本的文件中查找 4 个目标，检查第 801 行和 4 份文件引用。批处理从每 8 项建一个线程池改为整批复用，主机并行负载使耗时有波动，不能据此承诺固定降幅。检索结果也只覆盖上述稀疏分布。

## 本机回放

两版的 7 项任务均通过严格验收。对比三份配置、读取两个指定函数分别从 2 轮降至 1 轮，单文件读取、并行读取、查值、编辑和直接回答的轮数不变。

| 指标 | A | B |
| --- | ---: | ---: |
| 模型请求合计 | 10 | 8 |
| 13 个工具的定义，每次请求的 token 数 | 3,092 | 2,484 |
| 所有轮次的完整输入 JSON，含工具定义 | 53,628 | 38,630 |

用 `o200k_base` 对紧凑 JSON 计数，累计输入减少 28.0%。不含模型输出、协议开销或缓存折扣。回放依照工具返回的证据推进，能验证文件、证据、调用配对和最终回答格式。它无法衡量真实模型自主选择工具的准确率、计费或延迟。

## 复现范围

两份快照以 `2855eedf7` 为底，均使用 `7acf960d0` 的 `benchmarks/harness/{efficiency,local_model}.py`、`tests/perf/test_tool_workloads.py` 和 `tests/core/test_tool_selection.py`。B 叠加原始记录中 `overlay_files` 列出的 29 个同版本文件。批处理的 `tests/plugins/test_local_ptc.py` 夹具跟随各自版本，B 增加了别名缓存重置。结果包含共享工作区同期的工具说明压缩、文件预读和注册表优化，不能单独归因于某处修改。

在各自快照的根目录执行以下命令。回放计数需测试环境安装 tiktoken。

```bash
export QT_QPA_PLATFORM=offscreen LOGURU_LEVEL=ERROR
export PYTHONPATH="$PWD/drifox-zero:$PWD"
python -m pytest -q -s tests/perf/test_tool_workloads.py
for task in read compare parallel symbols search edit answer; do
    python -m benchmarks.harness.efficiency "$task" --encoding o200k_base
done
```

## 在线对照限制

独立的在线探测中，MiniMax-M3.1-Flash 三次均返回 HTTP 429，官方 OpenCode CLI 的 DeepSeek V4.1 Flash Free 一次返回 HTTP 429 并提示免费用量已达上限。没有得到有效的在线配对，四次失败请求均未计入回放结果。
