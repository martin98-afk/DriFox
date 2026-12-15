# 脚本调用（PTC）

v0.4 起支持 `script` 复用本地脚本文件与 `args` 传参。v0.3 使用主会话的通用嵌套调用接口。升级自 v0.1 时需要重启宿主一次；仅热加载到旧宿主会保留四个只读接口。已有会话可经 `tool_execute` 中转；无需 Node.js 或额外的模型 API。

## 调用语义

| 接口 | 失败时 | 用途 |
|---|---|---|
| `tools.call(name, args)` | 返回 `{ok:false, code, error}` | 可跳过的单步 |
| `tools.require(name, args)`、`tools.xxx(args)` | 抛出可 `try/catch` 的异常 | 必须成功的单步 |
| `parallel([()=>..., ...])` | 按序返回每个结果，单个失败不影响其他 | 独立只读批量 |
| `tools.defer(name, args)` | 返回 Promise，失败时 reject 可 `try/catch` | `await Promise.all` 真并发 |

`code` 取值：`tool_error`（工具自身报错）、`scan_limit`（扫描预算超限）、`unavailable`（拼写错误或工具不存在）、`arguments`（参数不是对象）。

**强制中止，`try/catch` 无法恢复**：权限拒绝、用户取消、超时、动作/查询预算超限、审批期间工具或 MCP 连接被替换。这类信号代表安全边界，不当普通错误吞掉。

Hook `BLOCK` 属于单次调用被策略拦截，返回 `{ok:false, error:"<hook 输出>"}`，脚本可继续其余步骤（与直调时把 hook 输出回填为工具结果一致）。

`tools.names()` / `tools.schema(name)` 是查询，单独 256 次预算；`call` / `parallel` 是动作，128 次预算。并行计入实际任务数。

## 动态工具接口

- `tools.names()` 列候选名称，可见不代表获准，执行时按参数重新检查。`tools.schema(name)` 返回 `{name, description, parameters}`。`tools.search(q)` 按关键词匹配名称与描述，返回 `[{name, description}]`（最多 20 条）。
- `tools.xxx(args)`、`tools["插件工具名"](args)` 或 `tools.call(name, args)`：按注册名调用，保留字 `names`、`schema`、`call`、`require`、`parallel`、`then` 用 `tools.call`。MCP 使用 `mcp__服务__工具` 全名。
- 普通调用返回 `{text, content?, data?, artifacts?, todos?, has_image?}`。原始结构化正文在 `content`，插件提供的数据在 `data`，不传递图片字节。下方四个接口保留原形状。
- 返回形状两种：`tools.call(name, args)` 才包一层 `{ok, error, ...}`，需先看 `ok`；`tools.require(name, args)` 与 `tools.xxx(args)` 成功直接返回数据本体，失败抛异常（`try/catch`）。
- 未直列的工具需会话具备 `tool_execute`，且中转和目标均获准。支持当前会话可用的文件编辑、终端、插件、已连接 MCP、交互等；提问等待用户回答，后台或子智能体工具按原契约返回任务句柄，不自动等待任务完成。普通工具的前后 Hook 仍生效。
- 副作用不回滚。`description` 应写清影响。禁止递归和越权调用，团队及子会话专用工具仍受原身份限制。

```js
const rows = tools.names().filter(n => n.startsWith('mcp__'))
    .map(n => tools.call('schema', n).name);
emit(rows);
```

## 并行约束

`parallel` 只接受注册时就声明 `ptc_parallel` 的安全只读工具，当前为 `read`、`list`、`glob`、`grep`。转发器、交互工具、MCP、写入与命令一律拒绝，最多 8 路；批次内任一工具在审批期间被替换则整批中止。

```js
const files = tools.glob({pattern: 'plugins/*/tools/*.py', limit: 100}).items;
const rows = parallel(files.map(path => () => tools.call('read', {path})));
emit(rows.filter(r => !r.ok).map(r => r.error));
```

`tools.defer` 把调用登记为 Promise，脚本让出控制权后由宿主批量执行：只读工具并发，写入与命令按序串行，结果顺序与入参一致。

```js
const [a, b] = await Promise.all([
  tools.defer('read', {path: 'README.md'}),
  tools.defer('grep', {pattern: 'timeout', include: '*.py'}),
]);
emit({head: a.text.slice(0, 80), hits: b.text.length});
```

## 调用示例

`description` 写目的，`code` 是 JavaScript 函数体（支持 `await`），`timeout` 可选，默认 20 秒、范围 1–120 秒。输出用 `emit(value)`、`text(str)` 或 `return value`；`image(blockOrDataUri)` 把图片带回消息；`artifact(path, description?)` 把已存在文件加入本次调用的成果栏（相对路径按工作目录解析，非普通文件忽略，可多次调用）。

```js
const page = tools.glob({pattern: 'plugins/system-ptc/**/*.py', limit: 20});
const rows = page.items.map(path => {
  const r = tools.read({path});
  return {path, nonempty: r.text.split('\n').filter(s => s.trim()).length,
          more: r.next_startline !== null};
});
emit({rows, next: page.next_offset});
```

- `tools.glob({pattern, path?, offset?, limit?, include_hidden?, max_entries?})`、`tools.list({path?, offset?, limit?})` 返回 `{items, next_offset}`。`glob` 给出路径，`list` 给出目录项名称，目录带 `[DIR] ` 前缀。下一页传 `offset: next_offset`，结束为 `null`。`include_hidden` 让通配符匹配点文件与点目录（`.drifox*`、`.worktrees`、`.git` 等仍排除，`.drifox-plugin` 插件清单目录例外可见）。`max_entries` 限制扫描目录项，超出报 `scan_limit`，不返回不完整结果。
- `tools.read({path, startline?, endline?, show_line_numbers?})` 返回 `{text, next_startline}`。一次至多 500 行，下一页用 `startline: next_startline`，结束为 `null`。只支持文本，正文沿用内置工具的行末处理，不适合按字节统计。
- `tools.grep({pattern, path?, include?, context?, files_only?, max_matches?, max_files?})` 返回 `{text}`，默认取 100 处、最多 500 处；默认跳过 `.worktrees`、`.drifox*`、`logs`，要搜这些目录需显式传 `path`。`max_files` 限制候选文件数，超出报 `scan_limit`。大仓库务必限定 `path`。

## 执行边界

每次一个 QuickJS 子进程，JS 堆上限 64 MiB；程序上限 128 KiB、最终结果默认 32 KiB；128 次动作、256 次查询，返回给脚本的单次数据上限 1 MiB，累计 8 MiB。最终结果超限时截断（提示前缀与保留内容合计不超过本次输出上限，默认 32 KiB，最大 80 KiB）并标注原始大小，中间结果超限仍然报错（截断会破坏脚本解析）。脚本开头注释可写 `// timeout_ms: 90000, max_output_tokens: 12000` 覆盖本次超时与输出预算（同一行可写多项，用逗号/分号分隔；只解析前 3 行）。用户停止或超时会结束脚本进程。等待输入、审批和工具耗时均计入预算。宿主同步工具及人工审批不会被强杀，返回后重新检查时限和取消状态。

仅在接入审批桥的主会话中运行。JS 不直接提供文件、网络、系统环境或 Node API；经批准的工具可以执行对应操作。进程分离和 JS 堆限额不等于操作系统级沙箱，也不限制宿主工具自身的内存用量。

## 复用脚本文件

把可复用编排用普通文件工具（`write` / `edit`）存成本地 `.js` 文件，之后用 `script` 参数直接执行，不再重复写同一段代码：

- `programmatic({description, code, args?, timeout?})`：内联 JS，一次性使用。
- `programmatic({description, script, args?, timeout?})`：运行已保存的脚本文件；`script` 是路径（相对工作目录或绝对路径），与 `code` 二选一。
- `args` 是传给脚本的参数对象，脚本内用 `args` 读取；未传时为 `{}`。预算、权限与 `code` 方式相同，脚本开头注释同样可设 `// timeout_ms / max_output_tokens`。
