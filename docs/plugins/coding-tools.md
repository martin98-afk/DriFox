# 编码助手的工具使用

## 日常使用

「能力管理」首页默认开启「按需加载工具」。常用工具直接提供给助手，其他已启用的工具由助手按任务查找。经常用到某个工具，可以在「工具」中搜索它，点开详情，选择「固定为常用」。如果模型不擅长搜索工具，可关闭首页的按需加载。加载偏好在新对话生效，已有对话保留原来的工具列表。

在「MCP」里点服务名，选择一种连接方式。

| 方式 | 何时连接 |
| --- | --- |
| 按需连接 | 助手需要时请求临时连接。用完由助手请求断开，没有空闲超时。 |
| 始终连接 | 开启总开关后随应用启动连接，适合经常使用的服务。 |
| 关闭 | 助手不能启动该服务。原先关闭的服务也需要手动选一次「按需连接」才允许临时启动。 |

工具加载和服务连接分开设置。关闭按需加载不会启动关闭或待用的 MCP。插件、助手、角色限制和启动审批照常生效。缺少工具搜索或中转入口时，主对话保留助手当前允许的工具列表。

配置文件中「始终连接」对应 `enabled: true`，「按需连接」对应 `enabled: false` 且 `onDemand: true`。其他禁用配置视作关闭。按需连接时，助手用 `mcp_manage` 临时连接服务，使用 `tool_search` 查询定义，使用 `tool_execute` 调用目标工具，用完再通过 `mcp_manage` 断开。

## 编码档位

在助手中心打开目标助手的「预置工具」，选择「编码」。下一条消息起，已注册的 `read`、`grep`、`glob`、`list`、`write`、`edit`、`multi_edit` 和 `bash` 可直接调用。其他工具（含 MCP）通过 `tool_search` 查参数，再用 `tool_execute` 调用，执行时沿用目标工具的审批。已有助手继续使用保存的档位。

- 计划中直接列出关键文件路径。原 `stage_files` 仅回显路径，不保存标记，已移除。
- 看函数附近的实现，用 `grep(pattern="^def load_config", include="*.py", context=8, max_matches=3)`。冒号标记命中行，短横线标记上下文行。相邻命中的上下文只展示一次。
- 列出引用文件，用 `grep(pattern="load_config", files_only=true, max_matches=20)`。上限按文件计，每个路径只显示一次。省略上限时，目录搜索会统计全部命中文件。结果超出显示范围时，可缩小路径或模式。
- 按范围读取，用 `read(path="settings.py", startline=101, endline=150)`。行号从 1 开始，两端均包含。默认每页 500 行。有后续内容时，返回头给出 `has_more=true` 和下次调用的 `next_startline`；到达文件末尾时返回 `has_more=false`。可编辑文本文件的 Read/Grep 头还会带四位内容指纹（`路径#xxxx`），用于识别引用对应的文件版本；超出快照大小上限时不显示。
- 连续使用 `edit`、`multi_edit` 时可省略 `ref`。工具会合并本会话中该文件当前版本已读的区间，按修改后的行号继续编辑。传入旧 `ref` 做行编辑时，行号仍以原快照为准。`grep` 只授权命中行或长行中展示的片段。遇到外部修改时，重新读取受影响的区间。

- 按文件名找路径时，`glob(pattern="**/*.py", limit=100)` 按工作区相对路径分页。把 `next_offset` 传给同一查询的 `offset` 可取下一页。`list` 使用同样的分页参数。目录变化后需重新从第一页枚举。
- 查看项目结构时，`scan_repo(path="app", max_depth=3, max_entries=150)` 优先展示浅层路径。达到条数上限时，可以指定某个子目录继续扫描。
- 终端结果包含退出码。长失败日志按「上下文管理阈值 → 命令失败日志落盘阈值」处理，默认 4,000 字符。摘要保留诊断片段、日志尾部和完整文件路径，可直接用 `read` 取回。
- `tool_search(queries=["查工单"])` 展开最佳匹配的参数并简列其他候选。用 `tool_names` 可精确取回完整定义。多个大定义超出展示预算时，返回可单独查询的名称。
- `webfetch(url=..., max_chars=6000)` 读取网页正文。下一页沿用 URL 和格式，将 `next_offset` 传给 `offset` 并带上 `snapshot`。系统优先复用已抓取的正文，缓存淘汰后校验重新抓取的版本。页面变化会明确提示从头读取。

## 工具结果视图 v1

工具在 `register` 时传 `result_view=回调`。回调只处理该工具的一次完成结果。返回 `None`、异常或不支持的版本时沿用原有渲染；`render_mode="none"` 仍不展示。示例见 `plugins/system-core/tools/file_tools.py` 的 `_read_result_view`。

```python
def result_view(ctx):
    if not ctx["success"]:
        return None
    return {"version": 1, "header": True, "items": [{"kind": "text", "text": "已完成", "muted": True}]}
```

- `ctx` 包含 `version`、`name`、`arguments` 副本、`result` 文本、`success` 和 `image_info`。在卡片投影时运行，避免联网、启动任务或持有宿主对象。
- `header` 默认保留标准标题。`items` 按顺序展示 1 至 16 项；`text` 是纯文本（1 至 4096 字符）。`image` 必须先调用 `ctx["image_info"]("path")` 或 `"file_path"`，再用相同的 `arg`、1 至 512 的整数 `width` / `height` 和 `action="preview_image"`。相对路径须声明 `workdir.read`。历史回看使用当前文件，不保存原图副本。
- 展示层只接收数据，不执行插件返回的 HTML 或脚本。结果视图本身没有折叠按钮，分组仍由消息输出模式决定。聚焦总结把 `read` 归到执行过程。没有视图能力的渲染路径仍使用常规工具结果。
- 单插件工具重载在暂存表验证后替换，失败保留原工具与过滤器。`metadata["on_plugin_unload"]` 用于释放登记资源；共用管理器请复用同一个回调或绑定方法。加载器不回滚插件自行产生的文件写入等外部副作用。
