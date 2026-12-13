# 本地程序化工具调用（PTC）

v0.2 使用主会话的通用嵌套调用接口。升级自 v0.1 时需要重启宿主一次；仅热加载到旧宿主会保留四个只读接口。已有会话可经 `tool_execute` 中转；无需 Node.js 或额外的模型 API。

## 动态工具接口

- `tools.names()`：列候选名称。可见不代表已获批准，实际执行时按参数重新检查。`tools.schema(name)` 返回 `{name, description, parameters}`。这两个查询也计入 128 步预算。
- `tools.xxx(args)`、`tools["插件工具名"](args)` 或 `tools.call(name, args)`：按注册名调用，保留字 `names`、`schema`、`call`、`then` 用 `tools.call`。MCP 使用 `mcp__服务__工具` 全名。
- 普通调用返回 `{text, content?, data?, artifacts?, todos?, has_image?}`。原始结构化正文在 `content`，插件提供的数据在 `data`，不传递图片字节。下方四个接口保留原形状。
- 未直列的工具需会话具备 `tool_execute`，且中转和目标均获准。支持当前会话可用的文件编辑、终端、插件、已连接 MCP、交互等；提问等待用户回答，后台或子智能体工具按原契约返回任务句柄，不自动等待任务完成。普通工具的前后 Hook 仍生效。
- 编排按顺序执行，**失败即停，之前的写入、命令或外部动作不会回滚**。不要盲目重跑产生副作用的脚本。`description` 应写清影响。禁止递归和越权调用，团队及子会话专用工具仍受原身份限制。

```js
const names = tools.names();
const candidates = names.filter(n => n.startsWith('mcp__'));
emit(candidates.map(n => tools.schema(n).name));
```

直接对模型说：“用 programmatic 找出 plugins/system-ptc 下的 Python 文件，统计每个文件前 500 行里有多少行非空，只返回文件名、非空行数和是否还有下一页。”

## 调用示例

`description` 写目的，`code` 是同步 JavaScript 函数体，`timeout` 可选，默认 20 秒、范围 1–60 秒。

```js
const page = tools.glob({pattern: 'plugins/system-ptc/**/*.py', limit: 20});
const rows = page.items.map(path => {
  const r = tools.read({path});
  return {path, nonempty: r.text.split('\n').filter(s => s.trim()).length,
          more: r.next_startline !== null};
});
emit({rows, next: page.next_offset});
```

- `tools.glob({pattern, path?, offset?, limit?})`、`tools.list({path?, offset?, limit?})` 返回 `{items, next_offset}`。`glob` 给出路径，`list` 给出目录项名称，目录带 `[DIR] ` 前缀。下一页传 `offset: next_offset`，结束为 `null`。
- `tools.read({path, startline?, endline?, show_line_numbers?})` 返回 `{text, next_startline}`。一次至多 500 行，下一页用 `startline: next_startline`，结束为 `null`。只支持文本，正文沿用内置工具的行末处理，不适合按字节统计。
- `tools.grep({pattern, path?, include?, context?, files_only?, max_matches?})` 返回 `{text}`，默认取 100 处，最多 500 处；沿用内置搜索的预览与截断规则。
- 每次调用独立运行，最后一次 `emit` 提交一个可用 JSON 表示的值。未输出、工具错误、拒绝或超过预算将终止本次程序。中间结果不逐条添加为会话消息，最终值会发送给模型，已有工具 Hook 仍可接收子调用事件。

## 执行边界

每次一个 QuickJS 子进程，JS 堆上限 32 MiB；程序及最终结果各 32 KiB；最多 128 次串行子调用，返回给脚本的单次数据上限 1 MiB，累计 8 MiB。用户停止或超时会结束脚本进程。等待输入、审批和工具耗时均计入预算。宿主同步工具及人工审批不会被强杀，返回后重新检查时限和取消状态。

仅在接入审批桥的主会话中运行。JS 不直接提供文件、网络、系统环境或 Node API；经批准的工具可以执行对应操作。进程分离和 JS 堆限额不等于操作系统级沙箱，也不限制宿主工具自身的内存用量。
