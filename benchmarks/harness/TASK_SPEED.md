# DriFox 单任务耗时与 token 验收

目标是在模型、用户请求和测试文件相同的条件下，衡量一次任务的实际完成时间与模型用量。每题在两个版本分别运行一次，按题交替 A/B 和 B/A 的顺序。重复测量会更换随机种子，并翻转先后次序。

## 测量方式

- 通过无界面的桌面后端和 `run_oneshot` 运行真实工具循环。每次新建进程、会话和临时目录。计时从派发用户请求开始，到收到最终结果并完成会话收尾为止。包含提示构建、工具、网络、模型生成、失败重试与落库，不含创建 Qt 和后端的冷启动。
- 用量来自 Anthropic Messages 流。每次请求累计输入、缓存读取、缓存写入和输出，缓存部分只计一次。成本与 token 总量是不同指标。任意一轮没有完整用量，整对样本只参与时间与质量统计。
- 任务涵盖直接问答、单文件查询、两种多文件汇总、配置检索、修改配置、写入报告、查找文件名和一次 Python 边界修复。直接问答用固定算式，其余题由种子生成内容或文件名。写入题逐字节检查目标和输入，报告末尾允许一个换行。修复题要求指定单个运算符变更，不运行模型生成的代码。新增的 `shipping` 题另检查免运费门槛，允许含正确金额的自然语言回复，忽略计划和追问里的金额。
- 只允许基准目录中的查询和题目指定的写入。禁用 shell 命令、脚本和对外操作，记录被拒绝的调用。由此产生的重试计入耗时。基准仅适用于受信任的两份 DriFox 源码，不能作为运行不受信任代码的隔离环境。
- 同一轮最多调用模型八次，单进程上限 180 秒。超时、失败、缺少用量和格式错误使运行命令返回非零，已完成的记录仍逐行保存。统计时若出现缺失配对，不将缺失样本视为零开销。

## 复测

选用一份独立的优化前源码目录。当前分支的测试脚本会在两份目录运行，所以基线本身无需包含新脚本。先配置成对的 HTTPS 接口 `ANTHROPIC_BASE_URL` 和 `ANTHROPIC_API_KEY`。只有显式指定 `--live` 才会发出可能计费的模型请求。不要把密钥写入报告或命令行。

```bash
mkdir -p .perf_out/harness-speed
QT_QPA_PLATFORM=offscreen .venv/bin/python -m benchmarks.harness.task_speed \
  --live --baseline /path/to/old-drifox --model MiniMax-M2.5 --seed 20 --repeat 1 \
  --case direct --case lookup --case merge --case find --case edit \
  --case report --case explicit --case directory --case patch \
  > .perf_out/harness-speed/paired.jsonl
.venv/bin/python -m benchmarks.harness.task_speed_report .perf_out/harness-speed/paired.jsonl
```

可重复指定 `--case` 选择任务。报告允许多个文件，但同模型、同题、同种子、同版本只能有一条记录，防止把不同快照拼成一次测试。离线检查无需凭据。

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q \
  tests/perf/test_task_speed_report.py tests/perf/test_harness_efficiency.py \
  tests/perf/test_harness_reliability.py tests/core/test_explicit_reads.py
```

## 如何解读

每组按优化前、优化后的顺序列出统计值。降幅按配对总和计算，耗时还列出各组中位数。线上共享负载、缓存命中与限流会导致波动，单次样本不代表总体分布。

| 字段 | 统计口径 |
| --- | --- |
| `strict_success` | 进程正常结束，上述九题最终文字去首尾空白后完全匹配，全部指定文件一致。其他题采用各自的回答判分规则 |
| `without_plan_success` | 诊断用，仅额外去掉开头一段完整的 `<plan>`。不影响严格验收 |
| `timed_attempts` | 两边都记录到用时的尝试，含失败 |
| `timed_both_passed` | 两边都严格成功的任务耗时，包括用量缺失的请求 |
| `measured_attempts` | 两边都完整计量的尝试，含失败 |
| `both_passed` | 两边都严格成功且用量完整的任务。优先看这个口径下的 token 降幅 |
| `verified_file_changes` | 两边都正常结束且用量完整的写入题，文件逐字节满足要求。单独衡量落盘效果，回复格式仍按严格口径判定 |
| `all_cases_met_targets` | 只有所有配对完整、正确，且每题耗时至少下降 60%、总 token 至少下降 50% 才为真 |

## 执行路径

新会话在自动模式下保留常用工具和显式固定项。延后加载的工具仍能按需检索。唯一命中的内置只读工具可随提示带上短参数定义，调用仍经 `tool_execute` 复核。现有会话继续使用已冻结的工具列表。

请求明确指定小文件、单层文件名或简单检索时，主会话可以先通过正常工具调度器收集结果，再请求模型。它不直接写文件，不提前执行命令。读取最多四个文件，合计不超过 4096 字节。存在条件、审批限制、插件替换、签名要求或预算不足时回到常规路径。权限、工具钩子和调用前的工作区检查仍然生效。小文件写入后的回读只证明落盘内容，功能行为仍需相关测试。

Anthropic Messages 使用任务内独占的 HTTP 连接池。流释放响应，工作线程结束时关闭客户端。切换原生协议、端点或凭据时主工作线程会重建连接。独立请求仍可自建客户端。
