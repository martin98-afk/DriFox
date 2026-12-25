---
description: Tools（工具插件化）开发指南——文件位置、最小模板、关键约束、排障与样例
---

# Tools（工具插件化）组件开发

> 工具作为插件的一部分注册：schema / impl / 图标 / 中文名 / 危险级别 / 分组 / 别名
> 全部由插件声明，主程序（ToolRegistry）只负责聚合与分发。

### 文件位置

```
<plugin>/
├── tools/
│   ├── my_tool.py        ← 每个工具文件暴露 register(registry)
│   ├── icons/            ← 深色图标（tools/icons/*.svg）
│   └── icons_light/  ← 浅色图标（可选，缺省回退深色版）
└── .drifox-plugin/
    └── plugin.json       ← components.tools = true
```

### 最小模板

```python
# tools/my_tool.py
from app.plugins.sdk import ToolResult

def _my_impl(tool_ctx, **kwargs):
    """impl 签名：impl(tool_ctx, **kwargs)
    tool_ctx: workdir / session_id / call_id / env / services
    """
    return ToolResult(True, content="工具已运行")

def register(registry):
    registry.register(
        "my_tool",
        {"type": "function", "function": {"name": "my_tool", "description": "描述", "parameters": {"type": "object", "properties": {}}}},
        impl=_my_impl,
        danger="safe",        # 必填：safe | dangerous（未声明拒绝注册）
        icon="my_tool",       # SVG 文件名（tools/icons/ 下）
        cn_name="我的工具",    # 中文显示名
        group="工具组",        # 权限卡片分组
        description="权限卡片描述",
        aliases=["MyTool"],   # 可选：Claude Code 风格别名
    )
```

### 注册元数据（registry.register 参数）

| 参数 | 必填 | 说明 |
|------|------|------|
| name | ✓ | 工具名（小写，LLM 可见） |
| schema | ✓ | OpenAI function schema（description 给 LLM） |
| impl | 平台工具✓ | 执行函数 impl(tool_ctx, **kwargs) → ToolResult/str/dict |
| danger | ✓ | safe / dangerous（插件工具强制声明） |
| icon | 建议 | SVG 文件名（不含扩展名） |
| cn_name | 建议 | 中文显示名（消息卡片/权限卡片） |
| group | 建议 | 权限卡片分组（**同时是能力分组**，见下） |
| description | 建议 | 权限卡片行内描述 |
| aliases | 可选 | Claude Code 风格别名（hook/命令解析用） |
| result_view | 可选 | 完成后的结构化视图回调，见下节 |
| team_only | 可选 | 仅在团队场景使用 |
| render | 可选 | body 渲染闭包：render(result, tool_name, tool_args, success) -> str\|None |
| render_mode | 可选 | `""`=默认折叠卡 / `"inline"`=单行紧凑(无body) / `"expand"`=无折叠展开 / `"none"`=不渲染 |
| preview | 可选 | 自然语言预览闭包：preview(tool_args) -> str（inline 卡/折叠头） |
| summarize | 可选 | 压缩摘要闭包：summarize(tool_name, tool_args, content) -> str（历史压缩） |
| metadata | 可选 | 行为标记 dict（见下表） |

### 发现、加载与权限

- `name` 要稳定，`cn_name`、`aliases` 写用户会搜索的说法，`group` 与操作匹配。描述首句写清动作、对象、边界。`metadata["discovery_intent"]` 只复用宿主已有且语义相符的意图，如 `file_read`。不确定时省略，避免抢占无关查询。无需插件另建索引或改用户偏好。
- 分别验证 `tool_search(mode="discover", queries=[...])` 的自然表达、按 `tool_names` 精确查参数、角色禁用和实际调用。既有会话的工具 Schema 会冻结，注册表更新后可经 `tool_execute` 中转。另建会话验证加载偏好。搜索命中不授予执行权限。排查 MCP 时分开看服务启用、连接状态和工具可见性。
- 只有确实安全、可重入、互不依赖的工具才设 `metadata={"ptc_parallel": True}`。脚本并发还要求 `danger="safe"`，且无 `resolve_call`、`nested_tools`、`interactive`、`ordered_calls` 等冲突标记。勿依赖插件级默认继承。执行任意命令必须标为 `dangerous`，禁止为并行或免确认而降低危险等级。
- 资源清理可在 `metadata["on_plugin_unload"]` 放无参幂等回调。共享资源复用同一回调，验证重载失败保留旧工具、成功替换及卸载时释放。

### 结构化结果视图 v1

注册时传 `result_view=回调`。回调读取 `ctx["success"]`、`ctx["result"]` 和参数副本 `ctx["arguments"]`，只返回数据，禁止网络和启动任务。示例见 `examples/tool-plugin/tools/example_tool.py`。
返回 `{"version": 1, "items": [{"kind": "text", "text": "已完成"}]}`，可选 `header` 布尔值。每个视图 1–16 项，文本 1–4096 字符。失败返回 `None` 回退，`render_mode="none"` 仍不展示。
图片先通过 `ctx["image_info"]("path")` 或 `"file_path"` 确认资源可用，再返回 `{"kind":"image","arg":"path","width":160,"height":120,"action":"preview_image"}`，arg 与查询键相同，宽高均为 1–512 整数。相对路径需声明 `workdir.read`。验证历史回看时源文件已变更或删除的情况。

### 渲染三闭包（主程序零工具名硬编码）

> 工具的**渲染完全由插件声明**：主程序 `render_helpers` 只做闭包路由 + 通用兜底。
> 参考 `plugins/system-interact/tools/`（bash 终端块、question 弹窗、screenshot 图片、
> codegraph 结构化、edit diff 均为插件闭包实现）。

```python
def _render_body(result, tool_name, tool_args, success):
    """完成框 body 渲染：返回 HTML 字符串；None 回退默认渲染（文本/表格/diff/echarts）"""
    from app.plugins.sdk import html_escape, scale_font_size, global_font_family
    raw = getattr(result, "content", "") or ""
    return f'<pre style="...">{html_escape(raw)}</pre>'

def _preview(tool_args: dict) -> str:
    """自然语言参数预览（inline 卡/折叠头标题）；空串回退 key=value"""
    return f'处理 "{tool_args.get("path", "")}"'

def _summarize(tool_name, tool_args, content) -> str:
    """历史压缩的 1 行摘要；未注册回退通用 [name] args (N chars)"""
    return f"处理了 {tool_args.get('path', '')}"
```

### metadata 行为标记

| 标记 | 值 | 效果 |
|------|-----|------|
| `permission_arg` | str | 权限检查提取该参数（`PermissionResolver.resolve(name, arg)`） |
| `permission_task` | true | 子智能体分发权限（`resolve_task(首个 agent)`） |
| `protect` | true | 压缩时结果完整保留（历史压缩跳过裁剪） |
| `interactive` | true | 交互式工具：UI 弹窗处理、子智能体禁用执行 |
| `ui_managed` | true | 专属 UI 工具：不创建通用流式工具块 |
| `operation_icons` | dict | 按参数值切换图标（如 lsp 的 operation→图标） |
| `subagent_task` | true | 子智能体任务卡：表格渲染 + 日志按钮 |

### group 能力分组

工具注册的 `group` 同时是权限卡片分组与**能力分组**，主程序按 group 驱动能力判定（不写死工具名）：

- 「文件写入」分组（write/edit/multi_edit）→ 团队 `can_write`、文件备份跟踪、自动 LSP 诊断
- 新写工具注册到该 group 即自动获得备份/诊断能力

### impl 签名与 tool_ctx

```python
def _impl(tool_ctx, **kwargs):
    # tool_ctx 键：
    #   workdir     当前工作目录
    #   session_id / call_id   会话上下文
    #   env         api_keys / app_data_dir / desktop_automation_enabled
    #   services    平台能力接口（todo/terminal/subagent/team/lsp/codegraph/
    #               mcp/ask_user/skills/diagnostics）— 仅平台工具需要
    ...
```

- 纯逻辑工具（文件/网络/桌面）：impl 用标准库/第三方库独立实现，不依赖主程序
- 平台工具：通过 `tool_ctx["services"]` 调用平台能力，不直接访问主程序内部
- 要读插件自己的配置 / 发 HTTP / 起后台任务：走能力池，别直连宿主模块

| 需求 | 能力 | 别用什么 |
|------|------|---------|
| 读自己插件的配置（如搜索 API key） | `plugin.config.read`（ui / tool 两面都开） | `PluginConfigStore` |
| 发一次 HTTP 请求 | `net.http`（宿主统一证书/超时/10MB 上限） | 自己拉 `httpx` |
| 要一段模型输出 | `model.complete`（请求头由宿主组装） | 自建 openai client |
| 长任务 | `task.background`（句柄可取消/报进度，回调回主线程） | 裸 `threading.Thread` |
| 存第三方密钥 | `secret.read` / `secret.write`（系统密钥库） | 明文写 `plugin_data/*.json` |

```python
from app.plugins.sdk import caps_for

read_cfg = caps_for("plugin.config.read", plugin="my-plugin", surface="tool")
api_key = read_cfg("api_key", "") if read_cfg else ""
```

### 成果栏（ToolResult.artifacts，免声明）

工具产出文件/媒体 → 消息卡片成果栏：`ToolResult` 带 `artifacts` 字段即自动挂栏
（无需声明 `ui.artifacts.show`；成果归属产生它的那一轮，新卡不继承）：

```python
return ToolResult(True, content="已导出", artifacts=[
    {"path": "out/report.png"},                          # kind 缺省按扩展名推断
    {"path": "out/demo.mp4", "kind": "video", "caption": "演示"},
])
```

条目形状：`{path, kind?, name?, width?, height?, size?, caption?, meta?}`；
kind ∈ image/video/html/text/file；空列表不改变已有成果。推送按 `path` 合并累积：
同轮多次工具产出、异步任务回填原卡都只带本次增量即可，不会覆盖该轮已有条目。
只有异步任务晚于轮次结束、需要回填发起轮次原卡时，才显式声明 `ui.artifacts.show`
并调 `show(items, target="call", call_id=tool_ctx["call_id"])`。

### 图标自包含

`tools/icons/*.svg`（深色）+ `tools/icons_light/*.svg`（浅色），渲染按主题加载（缺浅色版回退深色/qrc）。

### 热插拔

`tools/*.py` 文件增/删/改自动热生效（后台 watcher 轮询），无需重启；同根同名先注册者优先，跨根用户插件优先。注册变化与活跃会话的 Schema 快照分开验证。

### 参考

- `plugins/system-interact/tools/`（33 个系统工具真实案例）
- 最小可运行样例：本技能 `examples/tool-plugin/`

---
