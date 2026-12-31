# 脚本调用（PTC）

v0.4 起支持 `script` 复用本地脚本文件与 `args` 传参。v0.3 使用主会话的通用嵌套调用接口。升级自 v0.1 时需要重启宿主一次；仅热加载到旧宿主会保留四个只读接口。已有会话可经 `tool_execute` 中转；无需 Node.js 或额外的模型 API。

## 调用语义

| 接口 | 失败时 | 用途 |
|---|---|---|
| `tools.call(name, args)` | 返回 `{ok:false, code, error, text, data}` | 可跳过的单步 |
| `tools.require(name, args)`、`tools.xxx(args)` | 抛出可 `try/catch` 的异常 | 必须成功的单步 |
| `parallel([()=>..., ...])` | 按序返回每个结果，单个失败不影响其他 | 独立只读批量 |
| `tools.defer(name, args)` | 返回 Promise，失败时 reject 可 `try/catch` | 安全只读调用可并发，其余按序执行 |
| `await tools.batch(name, argsList, options)` | 默认逐项返回状态；`settle:false` 在失败时抛错 | 一次提交同一工具的整批参数 |

`code` 还可能为 `tool_error`（工具自身报错）、`scan_limit`（扫描预算超限）、`unavailable`（拼写错误或工具不存在）、`arguments`（参数不是对象）、`request_too_large`（整条请求超过 2 MiB）、`parallel_not_allowed`、`call_limit`、`query_limit`、`result_too_large` 或 `result_budget_exceeded`。

**强制中止，`try/catch` 无法恢复**：权限拒绝、递归调用、用户取消、超时、审批期间工具或 MCP 连接被替换。调用数、目录查询数、单项回传或累计回传超限会返回可捕获的错误结果，循环可以停止并 `emit` 已收集部分。单项超过 1 MiB 时返回 `result_too_large`，可缩小范围后重试；累计 8 MiB 用尽后返回 `result_budget_exceeded`，脚本应停止读取并输出已收集内容。脚本已调用 `emit` 或 `text` 时，强制中止的错误会附上最近一次快照，最多为当前输出预算与 8 KiB 中的较小值；快照更大时附头尾摘要。Agent Trace 显示快照原始大小和截断状态。已完成的副作用不回滚。

Hook `BLOCK` 属于单次调用被策略拦截，返回 `{ok:false, error:"<hook 输出>"}`，脚本可继续其余步骤（与直调时把 hook 输出回填为工具结果一致）。

`tools.names()` / `tools.schema(name)` 和 `tools.search(q)` 共用 256 次查询预算；每次执行最多 128 个子调用，批次按实际提交任务计数。达到上限后返回 `query_limit` 或 `call_limit`，供脚本捕获和停止。`tools.budget()` 提供 `remaining_calls`、`remaining_queries`、`remaining_result_bytes` 与 `remaining_ms`。在循环或分批前检查预算，可减少失败调用。

脚本遇到 `call_limit`、`query_limit`、`result_budget_exceeded` 或 `parallel_not_allowed` 时，应检查失败行的 `ok`、`code`、`error` 等字段，或直接交付包含失败行的结果。完全忽略这类失败并继续输出时，宿主会报告未处理的失败。读取状态只表示脚本看到了该结果，任务是否达成还需核验。

`tools.search(q)` 在本次脚本可用范围内复用本地工具索引，支持中英文编码意图，最多返回 20 项简述。用 `tools.schema(name)` 获取具体参数。

普通循环可直接检查错误码，保留已完成结果后停止：

```js
const rows = [];
for (const path of paths) {
  const row = tools.call('read', {path});
  if (!row.ok && ['call_limit', 'result_budget_exceeded'].includes(row.code)) break;
  rows.push(row);
}
emit(rows);
```

## 动态工具接口

- `tools.names()` 列候选名称，可见不代表获准，执行时按参数重新检查。`tools.schema(name)` 返回 `{name, description, parameters}`。`tools.search(q)` 按关键词匹配名称与描述，返回 `[{name, description}]`（最多 20 条）。
- `tools.xxx(args)`、`tools["插件工具名"](args)` 或 `tools.call(name, args)`：按注册名调用，保留字 `names`、`schema`、`call`、`require`、`parallel`、`defer`、`budget`、`artifact`、`then` 等用 `tools.call`。脚本内建 `artifact` 请用 `artifact(path, desc)` 或 `tools.artifact(...)`，不要用 `tools.call("artifact", ...)`。MCP 使用 `mcp__服务__工具` 全名。
- 普通调用返回 `{text, content?, data?, artifacts?, todos?, has_image?}`。原始结构化正文在 `content`，插件提供的数据在 `data`，不传递图片字节。下方四个接口保留原形状。
- 通用代码优先使用 `tools.call(name, args)`，始终可读 `ok`、`error`、`text`、`data`。无文本时 `text` 为空串。成功时 `data` 优先取插件数据，否则为原结果。兼容旧脚本，保留 `items`、`todos` 等原结果顶层字段。`parallel` 的每一项和 `defer` 成功值使用同一结构。
- `tools.require(name, args)` 与 `tools.xxx(args)` 成功直接返回原结果。失败时和 `defer` 一样抛出或拒绝，异常上可读 `code`、`text`、`data`。
- `tools.todowrite({todos:[]})` 清空当前窗口的待办和看板，回读 `tools.todoread().todos` 得到 `[]`。
- 脚本中的 `bash` 跳过通用行数压缩，仍受单次和累计数据预算约束。成功时 `text` 含退出码前缀。非零退出时 `tools.call` 返回 `ok:false`，`text` 保留标准输出和标准错误，`data.exit_code` 给出退出码。进程未启动时可能没有 `data`。
- 未直列的工具需会话具备 `tool_execute`，且中转和目标均获准。支持当前会话可用的文件编辑、终端、插件、已连接 MCP、交互等；提问等待用户回答，后台或子智能体工具按原契约返回任务句柄，不自动等待任务完成。普通工具的前后 Hook 仍生效。
- 副作用不回滚。`description` 应写清影响。禁止递归和越权调用，团队及子会话专用工具仍受原身份限制。

```js
const rows = tools.names().filter(n => n.startsWith('mcp__'))
    .map(n => tools.schema(n).name);
emit(rows);
```

## 并行与批处理

`parallel` 只并发执行注册时声明 `ptc_parallel` 的安全只读工具，当前为 `read`、`list`、`glob`、`grep`，最多 8 路。混入不允许并行的调用会在对应结果中返回 `parallel_not_allowed`，同批其他安全项继续执行。工具在审批期间被替换仍会中止整批。调用预算或回传预算不足时，结果末尾用一条错误记录汇总未执行项，并附从 0 开始的 `start_index` 与 `skipped_count`。

`tools.batch(name, argsList, options)` 对同一工具一次提交多组参数，减少脚本与宿主之间的往返。默认 `concurrency` 为自动模式，安全只读工具最多并行 8 路，其他工具按序执行。显式设为 `1` 可强制串行。显式设为大于 `1` 时，会并发执行同一工具的调用，即使工具没有 `ptc_parallel` 标记。每项仍单独经过会话可见性、参数校验、Hook 和权限审批。写入或 Bash 任务可能互相影响，只对彼此独立的任务使用。按输入顺序返回 `{ok,error,data,text}` 结果。预算不足时末尾追加一条错误汇总，含从 0 开始的 `start_index` 与 `skipped_count`，避免为大量未执行项重复生成错误行。`settle:false` 会在失败批次后停止提交后续任务并抛出首个错误，异常的 `results` 包含已返回的整批行，`completed` 只含成功项。并行波次中其他任务可能已经完成。单批内复用线程池，每组结束后检查预算和停止条件。批次执行中若已注册的本地工具被替换，后续调用中止，已执行项不会自动重放。

```js
const rows = await tools.batch('read', paths.map(path => ({path})));
const summary = rows.map(row => row.ok ? row.data.text.length : row.error);
emit(summary);
```

```js
const rows = await tools.batch(
    'bash', [1, 2, 3].map(i => ({command: 'sleep 1; echo ' + i})),
    {concurrency: 3}
);
emit(rows.map(row => row.text));
```

```js
const files = tools.glob({pattern: 'plugins/*/tools/*.py', limit: 100}).items;
const rows = parallel(files.map(path => () => tools.call('read', {path})));
emit(rows.filter(r => !r.ok).map(r => r.error));
```

`tools.defer(name, args)` 登记调用并返回 Promise。脚本让出控制权后，宿主并发执行连续的安全只读任务，遇到写入、命令或其他有序工具会先等待前面的读操作完成。比如同批的读、写、读依次看到写前和写后状态。结果保持输入顺序。

`Promise.all([tools.read(a), tools.read(b)])` 在构造数组时已同步完成两次读取，因为 `tools.read` 是同步快捷方式。要并发请使用 `tools.defer` 或下面的批处理接口。`bash` 可以产生副作用，因此 `tools.defer('bash', ...)` 会串行执行，包括只等待的命令。

```js
const [a, b] = await Promise.all([
  tools.defer('read', {path: 'README.md'}),
  tools.defer('grep', {pattern: 'timeout', include: '*.py'}),
]);
emit({head: a.text.slice(0, 80), hits: b.text.length});
```

## 调用示例

`description` 写目的，`code` 是 JavaScript 函数体（支持 `await`），`timeout` 可选，默认 20 秒、范围 1–120 秒。输出用 `emit(value)`、`text(str)` 或 `return value`；`image(blockOrDataUri)` 把图片带回消息；`artifact(path, description?)` 把已存在文件加入本次调用的成果栏（相对路径按工作目录解析，非普通文件忽略，可多次调用）。`tools.artifact(path, description)` 和 `tools.artifact({path, description})` 等价。若已启用成果栏工具，批量登记并返回可在正文引用的图片和视频路径可用 `return tools.show_artifacts({items}).text`，每项含 `path` 和 `description`。无需再调用 `artifact()`。

`emit` 和 `text` 共用一个输出位置，优先于 `return`。调用一次直接返回该值；多次调用按顺序追加为 JSON 数组，例如 `emit('a'); emit({b:1})` 返回 `["a",{"b":1}]`。Agent Trace 的 PTC 明细显示子调用数、失败数、最大并行度、工具调用预算用量、目录查询数、工具耗时、桥接请求与回传字节数、拒绝回传字节数、最终输出字节数、emit 快照大小和压缩估算。输出和快照大小均按 UTF-8 字节计量。

```js
const page = tools.glob({pattern: 'plugins/system-ptc/**/*.py', limit: 20});
const rows = page.items.map(path => {
  const r = tools.read({path});
  return {path, nonempty: r.text.split('\n').filter(s => s.trim()).length,
          more: r.next_startline !== null};
});
emit({rows, next: page.next_offset});
```

- `tools.glob({pattern, path?, offset?, limit?, include_hidden?, max_entries?})`、`tools.list({path?, offset?, limit?})` 返回 `{items, next_offset}`。`glob` 给出路径，`list` 给出目录项名称，目录带 `[DIR] ` 前缀。下一页传 `offset: next_offset`，结束为 `null`。`include_hidden` 让通配符匹配点文件与点目录（`.drifox*`、`.worktrees`、`.git` 等仍排除，`.drifox-plugin` 插件清单目录例外可见）。`max_entries` 限制扫描目录项；超出时返回已扫描部分，末尾提示不完整并在 `data.truncated` 标记。
- `tools.read({path, startline?, endline?, show_line_numbers?})` 返回 `{text, next_startline}`。一次至多 500 行，下一页用 `startline: next_startline`，结束为 `null`。只支持文本，正文沿用内置工具的行末处理，不适合按字节统计。
- `tools.readAll/globAll/listAll` 返回 `{kind, value, count, truncated, next, error}`。`readAll` 的 `value` 是文本，`globAll/listAll` 的 `value` 是数组。旧字段仍可在脚本中读取，但序列化输出只包含统一字段。多行文本页超过 1 MiB 时，`readAll` 会从同一行缩页重读，每次至少减半。每次读取均重新审批并占用调用预算。单行仍超限、被拒绝或预算耗尽时不会继续缩页。`globAll` 达到 `max_entries` 后会翻完已扫描部分，在 `truncated` 和 `error.code=scan_limit` 中说明扫描不完整。此时即使 `next=null` 也应缩小范围或提高扫描预算后从头扫描。页间遇到其他可恢复错误时保留已读内容，`error` 附错误码与消息，`next` 指向失败页的起始位置，可修正参数后续读。
- `tools.grep({pattern, path?, include?, context?, files_only?, max_matches?, max_files?})` 返回 `{text, truncated, refs?}`。默认 100 处、最多 500 处，`files_only:true` 时按文件计数并返回完整路径数组 `items`，无匹配时为空数组。命中上限、候选文件上限或展示长度导致结果不全时，`truncated` 为真。默认跳过 `.worktrees`、`.drifox*`、`logs`，要搜这些目录需显式传 `path`。大仓库请限定搜索范围。

一次脚本可先检索再批量读取，保留每个失败项。下面的例子只取每份文件的前 5 行。

```js
const found = tools.grep({pattern: '^def build', include: '*.py', files_only: true});
if (found.truncated) return {partial: true, paths: found.items};
const rows = await tools.batch('read', found.items.map(path => ({path, endline: 5})));
return rows.map((r, i) => ({path: found.items[i], ok: r.ok, result: r.ok ? r.text : r.error}));
```

## 执行边界

每次执行使用独立 QuickJS 子进程，JS 堆上限 64 MiB，程序上限 128 KiB。每条子调用请求按序列化后的 UTF-8 字节数计，包含工具名、参数和 JSON 包装，整批上限 2 MiB。请求超限会在执行前返回可处理的错误。工具返回给脚本的单次数据上限 1 MiB，累计 8 MiB。单项超限返回 `result_too_large`，累计预算耗尽返回 `result_budget_exceeded`，脚本可停止循环并输出已收集结果。

最终结果默认 32 KiB。超过预算时返回 JSON 对象，`truncated` 为 `true`，`original_bytes` 和 `limit_bytes` 分别记录原大小和预算，`preview` 最多包含头尾各 2 KiB，`preview_omitted_bytes` 记录省略字节数。直接解析外层对象即可，无需匹配提示前缀。单个工具回传上限 1 MiB，单次脚本累计回传上限 8 MiB。Map 和 Set 不会静默变成空对象，输出前请分别转换为 `Array.from(map.entries())` 和 `Array.from(set)`。BigInt 请先转为字符串或安全整数，循环引用需要先转换为无循环结构。

脚本开头注释可写 `// timeout_ms: 90000, max_output_tokens: 12000` 覆盖本次超时与输出预算（同一行可写多项，用逗号/分号分隔；只解析前 3 行）。用户停止或超时会结束脚本进程。等待输入、审批和工具耗时均计入预算。宿主同步工具及人工审批不会被强杀，返回后重新检查时限和取消状态。

仅在接入审批桥的主会话中运行。JS 不直接提供文件、网络、系统环境或 Node API；经批准的工具可以执行对应操作。进程分离和 JS 堆限额不等于操作系统级沙箱，也不限制宿主工具自身的内存用量。

## 启动与调度

源码运行的 macOS、Linux 等支持传递文件描述符的 POSIX 环境会按需启动一个独立的单线程 Python 解释器，预加载 QuickJS 并编译固定引导代码。Qt 宿主不执行 fork。每次调用使用全新的执行进程、JS 上下文和数据管道。程序和参数只在执行进程就绪后通过本次私有管道交付。宿主始终逐项检查工具可见性、参数和审批。

启动器空闲 60 秒后退出。连续处理 128 次后，下次调用前重建启动器，以限制连续创建进程时观察到的常驻内存增长。运行时文件更新会使旧启动器失效。Windows、打包版、启动器忙、启动帧超过 2 MiB 或预加载失败时使用原有 spawn 路径。预加载失败后 60 秒内直接走 spawn。已交付的脚本不会因执行失败自动重跑。

工具结果中的 `ptc_trace.launcher` 标记 `cold`、`warm` 或 `spawn`。前两者表示首次创建启动器或使用已有启动器。 `launch_ms` 记录宿主从发起启动到交付程序的耗时，spawn 模式下子进程仍可能在初始化。总耗时用 `elapsed_ms` 查看。

单个 `defer` 批次且无 JS 定时器时，宿主等待完成通知，最多等 10 ms 后重新检查取消和截止时间。需要并发处理慢 I/O 时可用 `parallel` 或 `defer`。短小的本地读取可先试同一脚本内的串行调用，线程调度也有成本。

### 本机基准

单独测量连续输出、中文及 emoji、超限预览可使用 `--only output`，详见[脚本输出对照与原始样本](../../benchmarks/harness/PTC_OUTPUT.md)。

在仓库根目录运行以下命令。基准使用真实 Worker、工具注册表、自动允许的审批回调和 QuickJS 子进程。脚本样本不会发起模型请求。

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python benchmarks/bench_ptc.py --rounds 7 --only engine,parallel,direct,batch --json
```

2026-12-26 在 macOS、Python 3.14.6 上，以 `82de927a2` 源码快照为基线，同一目录内只替换执行器、文件工具及两个 PTC 实现文件。两版各预热 2 次，取 7 轮中位数。20 个文件合计 2,122,364 字节，每次读取前 120 行。两版读取返回的汇总字符数均为 77,255，四次搜索均为 29,134。并行读取及搜索的成功数与任务数一致。

| 场景 | 基线 ms | 优化后 ms |
| --- | ---: | ---: |
| 空脚本 | 61.41 | 2.93 |
| 查询 20 次工具定义 | 64.27 | 3.87 |
| 串行读取 20 个文件 | 79.73 | 12.78 |
| 并行读取 20 个文件 | 75.61 | 14.24 |
| defer 读取 20 个文件 | 101.91 | 15.11 |
| 串行执行 4 次搜索 | 195.39 | 134.33 |
| 并行执行 4 次搜索 | 199.85 | 154.24 |
| 直接调用 read 20 次 | 9.80 | 9.49 |

首次完整调用单样本从 612.54 ms 变为 130.73 ms，包含宿主按需加载，不作为稳定中位数。单独连续运行 1000 次短脚本，包含周期重建，P50 为 2.66 ms，P95 为 3.64 ms，最大 54.84 ms。每 100 次采样的启动器 RSS 为 26.58–28.39 MiB。RSS 包含共享内存，不能直接作为独占内存用量。

## 复用脚本文件

把可复用编排用普通文件工具（`write` / `edit`）存成本地 `.js` 文件，之后用 `script` 参数直接执行，不再重复写同一段代码：

- `programmatic({description, code, args?, timeout?})`：内联 JS，一次性使用。
- `programmatic({description, script, args?, timeout?})`：运行已保存的脚本文件；`script` 是路径（相对工作目录或绝对路径），与 `code` 二选一。
- `args` 是传给脚本的参数对象，脚本内用 `args` 读取；未传时为 `{}`。预算、权限与 `code` 方式相同，脚本开头注释同样可设 `// timeout_ms / max_output_tokens`。
