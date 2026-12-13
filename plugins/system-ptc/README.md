# 本地程序化工具调用（PTC）

源码版安装锁定依赖后，彻底退出并重启 DriFox，打开新主会话。使用完整、编程或只读工具档位，确保 `programmatic` 和所需文件工具已开启。该插件依赖新版宿主审批桥，单独复制到旧版本不能运行。无需 Node.js 或额外的模型 API。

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

每次一个 QuickJS 子进程，JS 堆上限 32 MiB；程序及最终结果各 32 KiB；最多 128 次串行子调用，返回给脚本的单次数据上限 1 MiB，累计 8 MiB。用户停止或超时会结束脚本进程。宿主同步工具及人工审批不会被强杀，返回后重新检查时限和取消状态。

程序只通过上述接口调用当前工具表中可见且获准的内置工具。禁止任意工具中转、写入、命令、MCP、递归调用；子智能体等未接入审批的环境拒绝执行。JS 不提供文件、网络、系统环境或 Node API。进程分离和 JS 堆限额不等于操作系统级沙箱，也不限制宿主工具自身的内存用量。
