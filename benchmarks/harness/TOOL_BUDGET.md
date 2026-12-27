# 工具定义预算与按需检索实测

2026-12-27，macOS arm64，Python 3.14.6。测试使用内置插件、临时工作目录和本地模型回放。耗时是本地处理时间，字符数按 Unicode 字符统计。未测供应商计费 token 或在线任务通过率。

## 同一份工具快照的重复请求

每个已冻结的会话快照只缓存最近一组模型、有效工具预算和固定项对应的工具列表。每次仍解析有效窗口。切换角色、团队或会话按原有快照逻辑隔离。返回给调用方的工具列表仍深拷贝，缓存中不保存授权结果或工具返回值。

[性能测试](../../tests/perf/test_tool_budget_projection.py)加载系统工具，排除仅团队可见项。固定 13 个工具，对同一个快照交替清除和保留预算缓存。各做 13 组，每组 25 次，丢弃前两组后取每次调用中位数。计时包含深拷贝。两侧逐组核对内容相等。

| 窗口 | 直接提供的定义数 | 每次重算 | 复用已有结果 |
| --- | ---: | ---: | ---: |
| 4,096 | 4 | 426.69 µs | 84.93 µs |
| 8,192 | 7 | 505.38 µs | 107.46 µs |
| 128,000 | 13 | 165.02 µs | 150.37 µs |

小窗口需要为候选工具逐项估算成本并重建提示，复用收益更大。大窗口可以直接容纳全部常驻工具，主要耗时来自复制。耗时随主机负载变化，测试只约束正确性。

## 模型可见内容与调用次数

- 关闭 AI 接管时，助手插件在新主会话中隐藏 `checks`、`experience_id` 和 `experience` 模式。保留注册表、既有快照及开启接管时的完整契约。同一套 13 个工具按紧凑 JSON 统计，从 8,056 降到 7,776 字符。
- 用 `tool_search(queries=["glob","grep","read"], top_k=3)` 获取三个完整定义。在同一个注册表上分别加载基线 `2855eedf7` 和当前检索模块。基线首轮只给出 glob 的完整参数，返回 776 字符，再批量精确查询另两项，返回 1,428 字符。当前首轮给齐三项，共 2,019 字符。模型只需要一个候选时宜只查一个用途。首轮内容会随不同用途数量增加。
- 额外定义只使用候选和翻页提示排完后剩余的空间。重叠查询不重复展开相同首选。模型选择未确认、翻页、大型定义或空间不足时保留简述和按名称查询路径。
- 限定只暴露搜索和中转两个工具的测试会核对返回 JSON 和注册表一致，再经真实 worker 执行 glob、grep、read。每项都检查中转和目标审批，并验证目录、命中行和正文。调用顺序由测试驱动。
- 多步编码请求中，整条路径唯一且只缺一个短小的内置只读定义时，首轮提示可以直接附上参数。第三方覆盖、角色拒绝、多个定义缺失或超出提示长度时不走这条捷径。

整轮 `search` 回放在本次工作开始和后续复测时，转换后的 Anthropic 工具列表分别为 9,359 和 7,939 字符，均有 13 个工具。该口径包含传输格式及共享工作树并行修改的文案，不能归因于单项优化，也不能和上表的紧凑 JSON 直接比较。

## 复测

```bash
export QT_QPA_PLATFORM=offscreen
.venv/bin/python -m pytest -qs tests/perf/test_tool_budget_projection.py
.venv/bin/python -m pytest -q tests/core/test_tools_schema_snapshot.py tests/core/test_coding_discovery.py tests/plugins/assistant_hub/test_schema_filter.py tests/plugins/assistant_hub/test_tool_search.py
.venv/bin/python -m pytest -q tests/perf/test_harness_efficiency.py
.venv/bin/python -m benchmarks.harness.efficiency search
.venv/bin/python benchmarks/bench_tool_hotpaths.py --baseline 2855eedf7
```

最后一条在同一进程加载可信本地提交的文件工具，交替测量预热后的耗时。文件工具结果反映整个工作树的差异。工具预算对照使用第一条命令。
