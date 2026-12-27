# DriFox 文件编辑与失败恢复基准

2026-12-27。基线为 `bc592fad502f9f30e6ea759c92fcb69165e43f4b`。参见[脚本](edit_recovery.py)和[逐题记录](edit-recovery-20261227.jsonl)。

## 本次观察

本地只读统计了 macOS 应用数据目录会话库中直接调用的工具结果。按 success 字段，edit 有 74/392 次未成功，multi_edit 有 41/153 次，write 有 1/190 次。包括旧版本、真实外部修改和用户中途打断，未统计已归档文件和 programmatic 嵌套调用。这些数字用于选题，不能直接和合成题的成功率比较。未向模型发送历史记录。

另行核对了工作区开发库的 252 个新版日志会话。edit 有 237/1,475 次未成功，multi_edit 有 119/426 次，write 有 22/575 次。两个数据库可能有重叠，分开统计。

用[历史重试脚本](../bench_edit_history.py)在临时文本中重建补读场景。选择条件为匹配失败后，同路径在接下来的四次编辑内原样重发并成功的单次短串替换。旧版重传原文和替换内容，新版补读后只传事务号及修正项 id，均包含 path 和 description。开发库两版都通过 50/50，重试参数由 93,151 降至 4,600 字节。应用库两版都通过 8/8，由 16,928 降至 736 字节。这些是紧凑 UTF-8 JSON 的大小，仅衡量重试参数，未还原原始工程或整个会话。

### 三模型配对

每个模型每版本每题各一次，交替先后顺序。以下只汇总 phase=paired，数值按基线 → 候选排列。总 token 按供应商 usage，包含缓存输入。输出包括服务商计入输出的推理开销。

| 模型 | 文件完全正确 | 一次请求即正确 | 请求数 | 追加 read | 输出 token | 总 token |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| DeepSeek-Flash | 6 → 7 | 1 → 4 | 17 → 10 | 7 → 3 | 4,697 → 2,910 | 39,391 → 21,731 |
| gpt-6.2-sol | 6 → 7 | 4 → 6 | 11 → 8 | 2 → 1 | 1,442 → 612 | 87,719 → 24,279 |
| gpt-6.3-astra | 5 → 7 | 3 → 5 | 11 → 10 | 2 → 1 | 1,362 → 1,829 | 28,171 → 42,237 |
| 共 21 对 | 17 → 21 | 8 → 15 | 39 → 28 | 11 → 5 | 7,501 → 5,351 | 155,281 → 88,247 |

- 三款模型在基线的 mixed 题都曾收到成功结果，但行尾字节错误。其余一次基线失败是 duplicate 题调用的工具或路径不符合白名单，样本没有写坏文件。
- gpt-6.3-astra 在候选版 after_write 题先后两次调用失败，第三次完成，单题输出 1,101 token，基线为 456。后续独立复测一次完成，未替换配对记录。
- GPT 接口在任务规模相近时也出现过千级和万级的单次输入用量差异。缓存、网关附加内容和采样都有影响。一次小样本无法给出稳定的总 token 节省率或费用预测。请求数和落盘正确率是主要指标。
- MiniMax-M3.1-Flash 的配对中途遇到 HTTP 429 套餐额度上限，记录在 incomplete，未纳入配对汇总。前期连通性和调试调用未计入表格。

### 版本范围与复测

脚本在临时目录加载两套文件工具，当前 SDK 共用。source 是按顺序拼接 file_tools、_file_edit_v2、_file_read_v2、_tool_desc、_path_utils 五个 Python 文件原始字节后计算的 SHA-256 前 16 位。工作区并发开发期间每轮固定加载一次。

| 阶段 | 候选指纹 | 覆盖 |
| --- | --- | --- |
| paired | `833053bceb7d6090` | DeepSeek-Flash 七题 |
| paired | `23c3dc1429275455` | 两个 GPT 模型各七题 |
| recheck | `48d4e16b23581488` | 优化全文写入和局部区间计算后，两款 GPT 的 after_write、partial、mixed 共 6/6 正确 |
| nearby | `5258f93c87c73d8a` | 相邻补读提示调整后，两款 GPT 的 partial 均一次 read 加一次 resume 完成 |
| offline / timings | `5258f93c87c73d8a` | 固定参数 4/7 → 7/7，另有 12 万行本机性能对照 |

各阶段基线指纹均为 `c127563c89fe8e8c`。最终指纹没有重跑全部三模型矩阵。补读提示只在多个定位唯一的目标集中于 16 行、1,024 字符内时合并，保留原始权限检查。提示本身不授予编辑权。

### 本地时间

复用 [file_changes](file_changes.py) 的 12 万行夹具，4 轮交替版本顺序，每轮去掉一次预热，每版本每项合计 36 个样本。下表为全部有效样本中位数，计入文件操作和 diff 生成，计时后检查目标字节与差异内容。

| 路径 | 基线 ms | 候选 ms | 耗时变化 |
| --- | ---: | ---: | ---: |
| read 局部读取再 edit | 23.30 | 20.34 | −12.7% |
| write 覆盖已有文件 | 13.01 | 10.62 | −18.4% |
| 无快照 multi_edit 单项 | 8.44 | 8.54 | +1.2% |

最后一项在本次运行略慢，未证明提速。耗时是本机工具执行时间，不含模型推理、桌面渲染或网络。

## 复现

在仓库根目录执行。默认离线，无需密钥。--base 可指定本地可信提交，--cases、--versions 和 --rounds 可缩小范围或多次运行。

```bash
.venv/bin/python -m benchmarks.harness.edit_recovery
.venv/bin/python -m benchmarks.harness.edit_recovery --timings --rounds 4
# 可选，本机有开发会话库时运行
.venv/bin/python -m benchmarks.bench_edit_history .drifox/sessions.db
QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest -q tests/plugins/test_edit_line_scope.py tests/perf/test_edit_recovery_harness.py
```

仅显式加 --live 才请求模型并消耗额度。第一条读取 ANTHROPIC_BASE_URL 和 ANTHROPIC_API_KEY。第二条读取 RJFW_API_KEY，默认使用 https://s.rjfw.com/v1，可通过 RJFW_BASE_URL 指定对应的受信任 HTTPS 接口。

```bash
.venv/bin/python -m benchmarks.harness.edit_recovery --live --models DeepSeek-Flash
.venv/bin/python -m benchmarks.harness.edit_recovery --live --chat --models gpt-6.2-sol gpt-6.3-astra
```

每题先在临时目录实际执行预置步骤。after_write 先读再写，batch 读后做四处修改，missing 注入一个错误的原串，duplicate 注入重复命中，partial 只读前十行后尝试跨区间批改，mixed 合并混合行尾的两行，lines 合并第 9–10 行。离线用固定参数执行下一步，在线让模型从此处继续。预置操作不计为模型请求，历史包含在模型输入中。

模型仅能操作 sample.txt。每题最多 4 次推理、8 次工具调用，单次输出上限 1,024 token。每轮执行完整批次后检查文件字节，正确即停止，不计最终自然语言确认。calls 末尾的 ! 表示工具拒绝，resume 表示使用了事务号。wrong_write 表示结束时文件既非原文也非目标。HTTP 失败单独记录，不作为工具拒绝。脚本直接调用生产工具实现，未包含完整桌面会话、权限弹窗、上下文压缩及其它插件的开销。
