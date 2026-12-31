---
description: Agents（@智能体）开发指南——文件位置、21 个 frontmatter 字段全表、工具名映射、权限、执行器、排障与样例
---

# Agents（@智能体）组件开发

插件在 `agents/` 目录放 Markdown 文件，每个文件注册为一个 `@<name>` 智能体。frontmatter 是 YAML，正文是 system prompt。

### 文件位置

```
your-plugin/
├── .drifox-plugin/plugin.json   ← components.agents: true
└── agents/
    ├── my-agent.md              ← 注册为 @my-agent
    └── _avatars/                ← 可选，头像图片目录
```

`_` 或 `.` 开头的文件/目录被跳过，不会当成智能体注册。

### frontmatter 字段全表（21 个）

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `name` | str | 文件名 | 智能体标识。缺省用文件名（不含 `.md`） |
| `description` | str | 无 | **必填**，@ 列表和 LLM 都靠它判断何时选用 |
| `mode` | str | `None` | `"primary"` 可作主智能体 / `"subagent"` 仅子代理 / `"all"` 两者皆可 / `None` 不显示在 UI 但可作子代理 |
| `permission` | dict | `{}` | 工具权限表，键为工具名或 `"*"`，值为 `"allow"` / `"deny"` / `"ask"` |
| `temperature` | float | `None` | 采样温度。不写则用模型默认 |
| `top_p` | float | `None` | 核采样。不写则用模型默认 |
| `steps` | int | `None` | 最大迭代轮数。不写则用全局策略（默认 30/1000 视场景） |
| `model` | str | `None` | 指定模型。`None` 或 `"inherit"` 表示继承主智能体模型。**子智能体当前统一继承，此字段仅主智能体生效** |
| `model_tier` | str | `""` | 模型分档 `top` / `high` / `medium` / `basic`。与 `model` 二选一，`model` 显式指定时优先 |
| `display_name` | str | `""` | UI 显示名，缺省用 `name` |
| `hidden` | bool | `None` | `True` 完全隐藏不显示；`None` 按 `mode` 判定 |
| `color` | str | `None` | 头像色块颜色（`#hex` / `rgb()` / `hsl()`），`None` 用默认 |
| `avatar` | str | `None` | 头像相对路径，相对 `agents/_avatars/`。`None` 用 `color` 色块 |
| `prompt` | str | `""` | system prompt。**Markdown 正文会覆盖此字段**，正文非空时以正文为准 |
| `tools` | str \| list \| dict | `{}` | 可用工具。三种写法见下节 |
| `task_permissions` | dict | `{}` | 按子代理角色限制权限（键为角色名） |
| `inherit_history` | bool | `False` | 是否继承主对话历史 |
| `inherit_history_count` | int | `None` | 只继承最近 N 条消息，`None` 表示全部 |
| `inherit_history_max_chars` | int | `500` | **已弃用**，旧版每条消息最大字符数。新代码用下面那个 |
| `inherit_history_budget_ratio` | float | `0.6` | 继承的上下文最多占 context budget 的比例（0.1~0.8） |
| `executor` | dict | `None` | 执行器声明。`None` / `{"kind":"builtin"}` = 内置 LLM 循环；`{"kind":"acp","provider":"claude-code"}` = 插件注册的外部执行器 |

> ⚠️ **不存在 `role` 字段**。老文档写过 `role`，`Agent.from_dict` 里没有这个键，写了静默丢弃。角色定位靠 `prompt`（正文）+ `description` 表达。

### `tools` 的三种写法

```yaml
# 1. 逗号串（最接近 Claude Code 习惯）
tools: Read, Glob, Grep, Bash

# 2. 列表
tools:
  - Read
  - Glob
  - Grep

# 3. 字典（可显式关闭某工具）
tools:
  Read: true
  Glob: true
  Bash: false
```

三种写法都会经 `ToolNameMapper.to_native()` 归一成主程序内部名（`Read` → `read`），再过 `ToolNameMapper.is_known()` 过滤。**未知工具名静默丢弃**，不报错。写错名字的结果是这个工具对你的智能体不可用，而日志里什么都没有。

查可用工具名：在对话里问助手「现在能用哪些工具」，或跑 `/tools` 看完整清单。插件自己注册的工具（`tools/*.py`）也能在这里引用，名字即 `register` 时声明的 `name`。

**未知工具名会被静默丢弃**。名字拼错的结果是这个工具对你的智能体不可用，日志里什么都没有。所以写完一定要在真实对话里验证一次。

### `permission` 的取值

```yaml
permission:
  edit: deny
  multi_edit: deny
  write: deny
  subagent: deny
  "*": allow        # 兜底：未列出的工具全放行
```

- `allow` 直接执行
- `deny` 拒绝，工具调用返回失败
- `ask` 弹授权卡给用户

`"*"` 是兜底键，**建议总是写**，否则未列出的工具走主程序默认策略（通常是 `ask`，会频繁打断）。

### 最小模板

```markdown
---
name: sql-reviewer
description: 审查 SQL 语句的执行计划与索引使用，指出全表扫描与隐式类型转换。
mode: subagent
steps: 50
temperature: 0.2
permission:
  edit: deny
  write: deny
  "*": allow
tools: read, glob, grep
---

# Role

你是一个数据库性能审查员。用户会给你 SQL 语句或 ORM 查询代码。

# 工作方式

1. 先用 `grep` 找到涉及的模型定义与索引声明
2. 读 `read` 相关迁移文件确认实际索引
3. 对照执行计划指出问题：

- 全表扫描：缺索引或索引失效
- 隐式类型转换：字段类型与查询值类型不匹配
- N+1 查询：循环内查询

# 输出

按严重程度排序，每条给出：问题、证据（文件:行号）、修复建议。
```

对应的 `plugin.json`：

```json
{
  "name": "sql-tools",
  "components": { "agents": true }
}
```

### 主智能体 vs 子代理

`mode` 决定归一化行为（`Agent.is_primary()` / `Agent.is_subagent()`）：

| `mode` | 能当主智能体 | 能当子代理 |
|---|---|---|
| `"primary"` | ✅ | ❌ |
| `"subagent"` | ❌ | ✅ |
| `"all"` | ✅ | ✅ |
| 不写 / `null` | ❌（不显示在 UI） | ✅ |

`hidden: true` 会让 `is_primary()` 恒 False，不管 `mode` 写什么。

### 执行器（`executor`）

让这个智能体由外部程序驱动，而不是内置 LLM 循环：

```yaml
executor:
  kind: acp
  provider: claude-code
  options:
    sandbox: true
```

`kind` 指向某个插件在 `subagent_executors/*.py` 的 `register(pool)` 中用 `pool["runtime.executor.register"](Executor)` 注册的执行器类，`Executor.id` 与 `kind` 相同。清单声明 `components.subagent_executors` 和 `runtime.executor.register` 权限。`"builtin"` 是保留值，不可覆盖。

同 kind 后注册覆盖先注册。智能体配置里写了未注册的 kind 时，运行时 `create_executor` 抛 `ValueError`，UI 侧显示「xxx（插件未启用）」。

详见 `components/runtime-registries.md` §2。

### 头像

```yaml
avatar: reviewer.png       # 相对 agents/_avatars/
```

```yaml
color: "#4A90D9"           # 无头像时用色块
```

两个都不写则用名字首字 + 稳定哈希色。

### 排障

| 症状 | 原因 |
|---|---|
| `@xxx` 列表里看不到 | `mode` 未声明（`None` 不显示在 UI），或 `hidden: true` |
| 写了 `role` 字段没效果 | 没这个字段，改写到正文 |
| `tools` 里某个工具不生效 | 名字拼错被 `is_known()` 静默过滤，或用的是 Claude Code 名而非 DriFox 内部名 |
| 智能体行为不符合预期 | 正文（Markdown）优先于 `prompt` 字段，检查是不是两处都写了 |
| 每次工具调用都弹授权 | `permission` 没写 `"*": allow` 兜底 |
| 子代理报「执行器未注册」 | `executor.kind` 指向的插件没启用，或注册代码没跑 |
| 改了文件不生效 | 热重载有延迟，或 `plugin.json` 没声明 `components.agents: true` |

### 参考

**以下路径仅源码仓库可见**，装机用户环境里没有 `.py` 文件。本文已把所需信息全部写进正文，不依赖打开下列文件。

- 系统案例：`plugins/system-agents/agents/`（9 个内置智能体，**装机环境可见**）
- 动态注册（不走磁盘）：`ContributionRegistry.register_agent()`，见 `components/runtime-registries.md` §1
