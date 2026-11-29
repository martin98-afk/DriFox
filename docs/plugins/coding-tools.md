# 编码助手的工具使用

在助手中心打开目标助手的「预置工具」，选择「编码」。下一条消息起，已注册的 `read`、`grep`、`glob`、`list`、`write`、`edit`、`multi_edit` 和 `bash` 可直接调用。其他工具（含 MCP）通过 `tool_search` 查参数，再用 `tool_execute` 调用，执行时沿用目标工具的审批。已有助手继续使用保存的档位。

- 看函数附近的实现，用 `grep(pattern="^def load_config", include="*.py", context=8, max_matches=3)`。冒号标记命中行，短横线标记上下文行。相邻命中的上下文只展示一次。
- 列出引用文件，用 `grep(pattern="load_config", files_only=true, max_matches=20)`。上限按文件计，每个路径只显示一次。省略上限时，目录搜索会统计全部命中文件。结果超出显示范围时，可缩小路径或模式。
- 按范围读取，用 `read(path="settings.py", startline=101, endline=150)`。行号从 1 开始，两端均包含。默认每页 500 行。有后续内容时，返回头给出 `has_more=true` 和下次调用的 `next_startline`；到达文件末尾时返回 `has_more=false`。
