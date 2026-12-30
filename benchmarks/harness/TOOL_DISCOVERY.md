# 工具检索与请求量对照

2026-12-27，macOS arm64，Python 3.14.6。测试使用内置插件、合成文件和本机回放，未向模型供应商发送请求。

## 七项任务

[逐轮记录](tool-discovery-replay.jsonl)包含两轮计时和一轮独立计数。每轮两版都通过 7/7，工具调用均为 11 次。比较三份文件和读取两个 Python 定义各省一次模型往返。回放按已有证据决定是否需要工具请求，最后按预设答案回复。验收还检查真实文件、指定证据和工具调用 ID 配对。它可以检验调度与数据交付，无法衡量在线模型自主选工具的成功率。

| 任务 | 基线请求 | 当前请求 | 基线输入 token | 当前输入 token |
| --- | ---: | ---: | ---: | ---: |
| 直接回答 | 1 | 1 | 5,177 | 4,556 |
| 读取单个字段 | 1 | 1 | 5,356 | 4,733 |
| 并行读三份文件 | 1 | 1 | 5,577 | 4,966 |
| 逗号分隔的三文件比较 | 2 | 1 | 10,631 | 4,956 |
| 按名读两个 Python 函数 | 2 | 1 | 10,495 | 4,786 |
| 在单文件查值 | 1 | 1 | 5,317 | 4,691 |
| 修改配置 | 2 | 2 | 10,933 | 9,690 |
| 合计 | 10 | 8 | 53,486 | 38,378 |

用 tiktoken 0.14.0 的 `o200k_base` 对完整请求的紧凑 JSON 计数，累计减少 28.25%。两版均提供相同顺序的 13 个工具，列表本身从每次 3,074 降至 2,453 token，已计入表内。关闭 AI 接管的测试配置会省略不可用的经验检索和自动验收参数。计数不含回答、协议封装及缓存折扣，不能作为实际账单。

计时从派发请求到 CLI 单轮收尾。按题交替先运行的版本，第二组调换次序。第一组总耗时 7.581 → 8.332 秒，第二组 10.691 → 10.003 秒。两组合计 18.272 → 18.335 秒。主机有其他并行工作，本地回放没有模型推理耗时，未观察到稳定的整轮加速。

使用两份隔离的工作区快照，基线将下列 13 个文件还原为 `2855eedf7`，其余依赖和题单相同。当前版包含共享工作区同时进行的工具说明、按需参数投影、符号读取等改动。结果反映这组改动的整体效果。后续工作区继续变化，复测时数字可能不同。

- `plugins/tool_backend` 下的 `execution/explicit_reads.py`、`toolkit/capability_index.py`、`toolkit/capability_semantics.py`
- `plugins/assistant_hub/tools` 下的 `tool_search_tools.py`、`schema_filter.py`
- `plugins/system-core/tools` 下的 `file_tools.py`、`_file_read_v2.py`、`_file_edit_v2.py`、`terminal_tools.py`
- `system-ptc`、`system-question`、`system-web`、`system-interact` 的 `tools` 下依次为 `programmatic.py`、`question_tools.py`、`web_tools.py`、`interaction_tools.py`

## 大目录检索与准确性

严格多词查询利用最稀有必选词组的候选集合，对通用词的长倒排表做二分查找。自然语言已确定对象时，通用动作只对现有候选重排。保留全库词频、同义词、同分顺序和动态反馈。仅在正向候选很少时跳读，不截取固定数量的近似结果。别名索引随注册表版本失效，命中后重新校验别名、团队和会话权限。待连接服务只提示连接方式。

两次独立测量各在 3 万本地与 1 万模拟 MCP 条目上交替运行原排序器和当前排序器，每个查询各 17 次，取中位数。下表均为毫秒。每次都要求顺序和全部相关度分数一致。另用固定种子 826862 构造 2,335 个混合条目，600 组中英文查询、前缀、别名和反馈的差异检查全部一致。覆盖默认本地检索，未使用可选向量模型。

| 查询 | 基线第一组 | 当前第一组 | 基线第二组 | 当前第二组 |
| --- | ---: | ---: | ---: | ---: |
| 查询 ZX900 | 9.443 | 0.086 | 12.932 | 0.116 |
| ZX900 工单 | 18.055 | 0.085 | 66.172 | 0.138 |
| 查询发票 | 1.153 | 0.033 | 1.404 | 0.072 |
| 查询工单状态 | 55.467 | 44.390 | 102.334 | 66.257 |
| ZX900 | 0.0085 | 0.0083 | 0.0077 | 0.0073 |

宽泛查询仍要为全部相关候选打分。另测一万条目的热查询，第二组别名检索 2.983 → 0.026 毫秒，旧版 MCP 适配器精确查名 2.395 → 0.617 毫秒，原生名直查 0.0054 → 0.0066 毫秒。首次别名查询需要建索引。插件频繁重载或只查一次时不能直接套用热查询收益。

## 复测与边界

- 逗号列表只处理明确读取或比较命令，最多四个文件，沿用路径、字节预算、权限、审批和执行前复核。涉及敏感文件、授权条件或读取范围时交回模型判断。
- `read(mode="outline")` 仅返回索引，不给未读函数体签发编辑引用。先按名或按行读正文，再编辑可见部分。之前已经实际读取的范围继续有效。
- [检索基准](../../tests/perf/test_capability_index_scale.py)可在同一排序器上交替启用和关闭倒排表跳读，独立检查次序和分数。该对照只隔离跳读，与上表的整版对照口径不同。
- 最后一条命令需要测试环境提供 tiktoken。去掉 `--encoding o200k_base` 即可单独计时。

```bash
export QT_QPA_PLATFORM=offscreen
.venv/bin/python -m pytest -qs tests/perf/test_capability_index_scale.py
.venv/bin/python -m pytest -q tests/plugins/assistant_hub/test_capability_discovery.py tests/core/test_explicit_reads.py tests/tools/test_file_search_read.py tests/perf/test_harness_efficiency.py
for task in read compare symbols search answer parallel edit
do
  .venv/bin/python -m benchmarks.harness.efficiency "$task" --encoding o200k_base
done
```
