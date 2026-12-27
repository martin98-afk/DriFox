# 编辑重试基准

从项目根目录运行。脚本使用临时目录，不需要关闭主程序。默认以 `bc592fad502f9f30e6ea759c92fcb69165e43f4b` 的文件工具为基线，`--base` 可以指定其他可信提交。基线和工作区共用当前 SDK。

## 固定回放

```bash
.venv/bin/python -m benchmarks.bench_edit_recovery
.venv/bin/python -m benchmarks.bench_edit_tokens
.venv/bin/python -m benchmarks.bench_edit_history .drifox/sessions.db
```

- 第一条覆盖参数别名、重复片段、混合行尾、冲突拒写、写后继续编辑和事务修正。每个案例检查完整文件字节。
- 第二条把同一组短参数分别交给两版工具。基线不支持某种短写法时会拒绝，不能由此推断其模型调用失败率。
- 第三条只读本机指定会话库中支持版本日志的当前消息。按同一会话、同一路径，选取报找不到原文后在接下来四次编辑中原样重发并成功的 `oldString` 和 `newString`。逐个构造带占位首行的临时文本文件，模拟仅首行可见、失败、补读、重试。将原调用拆成独立替换项，统一成 LF，不执行文件内容，不向模型发送数据。重试参数按紧凑 UTF-8 JSON 统计字节。结果只适用于这一类补读情形，不能还原历史文件和全部失败根因。

## 多模型测试

只有加 `--live` 才请求模型，会消耗额度。环境变量 `RJFW_API_KEY` 用于 Chat Completions，`RJFW_BASE_URL` 可指定对应的 HTTPS 服务。另一套 Messages 测试使用 `ANTHROPIC_BASE_URL` 和 `ANTHROPIC_API_KEY`。只发送合成任务和工具契约，模型只可调用临时目录中的 `sample.py` 的 read、edit 和 multi_edit。

```bash
.venv/bin/python -m benchmarks.bench_edit_tokens --live --models gpt-6.2-sol gpt-6.3-astra --rounds 1 --output .perf_out/edit-tokens.json
.venv/bin/python -m benchmarks.bench_edit_recovery --live --models DeepSeek-Flash MiniMax-M3.1-Flash --output .perf_out/edit-messages.jsonl
```

Chat Completions 的四项任务中，`fresh` 从正常读取开始，`scope`、`typo`、`duplicate` 分别从未读到目标、空格差异、重复目标的固定失败调用开始。模型最多有三次请求机会，计量从收到上述上下文开始，包含后续请求重复携带的输入。按任务交替两版次序。首次产生文件变更就比对目标字节，未完成和错误写入单独统计。报告中的 `input` 和 `output` 来自服务端 usage，`argument_bytes` 仅计工具参数，`calls` 中的感叹号表示工具拒绝。模型采样、缓存和服务端附加上下文都会造成波动。建议同时比较成功数、误写、请求数和用量，分开看正常编辑与恢复。

`source_sha256` 为加载时两个编辑源码文件的联合摘要。加载后同一轮始终使用同一份内存模块。源码在运行中发生变化时 `unchanged` 为 false，结果仅代表加载的版本。网络失败单列，不填零计入成功率。若当前版本有未通过的任务、网络错误或源码变动，脚本保留报告并返回非零退出码。

## 重试约定

普通单次短串替换失败后，工具会提供事务号和原序号。只补读了缺失区域时，传 `resume` 和 `corrections=[{"id":2}]` 可复用原替换。纠正片段时可传 `corrections=[{"id":2,"oldString":"实际原文"}]`。若为消歧扩大了匹配范围，应同时补全 `newString`，保留新增的上下文。行编辑、批量全替换和标识符替换仍需完整修正项。未修正项绑定原快照，补读不扩大这些项的范围。提示中的候选内容只用于核对，提交时仍重新检查原文、唯一性、可见范围和区间重叠。
