# 编辑恢复配对实验与历史统计

2026-12-27，基线为 `bc592fad502f9f30e6ea759c92fcb69165e43f4b`。测试通过实际文件工具在独立临时目录修改合成文件，以最终字节判定结果。每条任务使用新窗口状态。未调用桌面窗口，也没有把真实会话正文、文件或路径交给模型。

## 历史样本

只读统计本机开发库 252 个采用新版消息日志的会话。只计可见工具消息，跳过旧格式会话、已撤销消息和未独立记录的嵌套调用。

| 工具 | 调用 | 未成功 |
| --- | ---: | ---: |
| edit | 1,475 | 237 |
| multi_edit | 426 | 119 |
| write | 575 | 22 |

前两项合计 356 次未成功。按返回首行分类，157 次找不到 oldString，41 次缺少有效操作组合，27 次 Python 语法检查失败，25 次超出已读范围，24 次混用短串和行参数，21 次替换对无效，15 次因用户插话跳过，另有 46 次其他情况。其后紧跟 read 的有 144 次，回传共 377,385 字符。相邻工具可能在执行不同任务，字符数不能等同于浪费的 token。

另有 50 个历史替换项在失败后四次同路径编辑内原样重发成功。在临时文件中重建补读场景，两版均通过 50/50。重试参数序列化后从 93,151 字节降到 4,600 字节，减少 95.1%。这只衡量重发参数，不代表整轮对话的 token 降幅。

## 真实模型配对

[逐次结果](edit-pairs-20261227.jsonl)记录了模型接口回传的标识和用量。每个模型、每个版本各做 4 个任务，交替先后顺序，每任务最多 3 次模型请求。3 个场景先注入固定的失败调用，另 1 个场景直接编辑。总量是服务端报告的 prompt_tokens 与 completion_tokens 之和，含失败任务消耗。预先构造的工具调用无模型生成费用，历史内容会计入后续输入。读取数不含统一准备的首次 read。

| 模型 | 通过数 | 后续 read | 请求 | 输入 token | 输出 token | 合计 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| gpt-6.1-sol | 3 → 4 | 2 → 1 | 7 → 5 | 38,038 → 21,761 | 2,276 → 417 | 40,314 → 22,178 |
| gpt-6.2-sol | 3 → 4 | 3 → 1 | 6 → 5 | 52,472 → 35,865 | 972 → 318 | 53,444 → 36,183 |
| 合计 | 6 → 8 | 5 → 2 | 13 → 10 | 90,510 → 57,626 | 3,248 → 735 | 93,758 → 58,361 |

| 场景 | 基线 token | 候选 token | 变化 |
| --- | ---: | ---: | ---: |
| 批量编辑时目标在已读区间外 | 28,900 | 16,172 | −44.0% |
| 空白差异导致原文失配 | 31,508 | 7,918 | −74.9% |
| 两处重复文本，只改一处 | 17,765 | 19,476 | +9.6% |
| 正常多处编辑 | 15,585 | 14,795 | −5.1% |

基线两次未完成都发生在补读任务。两版各 8 次任务均未留下错误文件。合计减少 37.75%，工具调用参数从 5,737 降至 1,446 字节。重复文本场景的两版请求数相同，候选输入量较高。每个组合只有一次测量，供应商的输入计量和模型策略有波动，不能据此推算日常会话节省比例、费用或长期误写率。

本轮两份工具源码拼接的 SHA-256 为 `df5805ad37277758ba29763e13941580215ccb7ba6e49a4910e288c6ca886fea`，实测期间稳定。共享工作区随后又更新了编辑内核，当前行为另用离线回归核对。前期试跑曾出现模型未完成、并行源码变动，以及 DeepSeek-Flash、MiniMax-M3.1-Flash、MiniMax-M4 所用通道限流和额度耗尽，均未混入这组完整对照。

## 本地验证和复跑

参见[另一组可靠性测试](../edit-reliability.md)。两组使用不同的合成任务和实测批次，单独统计。

`bench_edit_recovery` 的 12 项定向回放从 4 项通过升到 12 项，包含应拒绝的负例。另一组 [本机记录](edit-local-20261227.jsonl) 的 10 项回放从 3 项升到 10 项。两组场景有交集，应分别看待。3 MiB 文件连续读 12 页后，缓存保留引用由 7 个增加到 12 个，首个引用仍可编辑。缓存记账值从 22,020,544 降至 3,146,496 字节，该值不代表进程 RSS。

3 万行文件共改 60 处，7 次中位耗时包含定位、提交与 diff。原版本未漂移时 107.64 → 107.18 ms，变化很小。外部在文件头插入一行后 192.45 → 127.22 ms，降低约 33.9%。

在仓库根执行以下命令。基线会执行指定提交中的插件代码，只使用可信的本地提交。

```bash
.venv/bin/python -m benchmarks.bench_edit_recovery --history .drifox/sessions.db
.venv/bin/python -m benchmarks.bench_edit_history .drifox/sessions.db
.venv/bin/python -m benchmarks.bench_edit_recovery
.venv/bin/python -m benchmarks.bench_edit_tokens
.venv/bin/python -m benchmarks.edit_reliability --perf --rounds 7
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/plugins/test_{file_edit_v2,file_tools_hybrid,file_tools_v2_integration,edit_*,multi_edit_impl,tool_desc_preview}.py
```

以下命令会调用付费模型。第一条使用 RJFW_API_KEY 及可选的 RJFW_BASE_URL。第二条使用 ANTHROPIC_BASE_URL 和 ANTHROPIC_API_KEY，运行另外五个场景，按未缓存输入、缓存读取、缓存写入与输出求和，遇到已知套餐额度错误会停止。两个接口的用量和样本不能直接合并。

```bash
.venv/bin/python -m benchmarks.bench_edit_tokens --live --models gpt-6.1-sol gpt-6.2-sol --rounds 1 --output /tmp/edit-pairs.json
.venv/bin/python -m benchmarks.bench_edit_recovery --live --models DeepSeek-Flash MiniMax-M3.1-Flash MiniMax-M4 --rounds 1 --workers 2 --output /tmp/edit-recovery.jsonl
```
