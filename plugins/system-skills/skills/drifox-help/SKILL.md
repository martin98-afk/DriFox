---
name: drifox-help
description: "DriFox 当前能做什么、怎么用、能否直接帮我设置或排障。识别当前界面和控件，直接修改软件设置与插件配置，盘点和批量切换插件使用的供应商和模型。按本轮可用工具核对插件、原窗口 UI 开发、常用技能和工具、AI 接管、提醒钩子、MCP 临时连接与授权。也适用于桌面与 CLI、模型、历史会话、团队、项目指令、回合改动、日志和系统目录。"
license: GPL-3.0-or-later
compatibility: 随 DriFox 系统技能分发，任意项目可读
metadata:
  short-description: "DriFox 界面、UI 开发、技能和 MCP。软件与插件设置、供应商和模型配置优先用 drifox_settings 查运行状态，manage_settings 直接修改，无需搜索项目文件。"
---

# DriFox 使用与操作

先分清用户是在问用法、询问本机状态，还是已要求动手。能用当前授权完成的操作直接做并验证。用户只问状态时只读，不改偏好、不启动服务。已知目标和参数就用对应入口，无需每次先查总览。

## 当前对话能做什么

- 想了解全貌，用 `tool_search(mode="list")` 看当前会话入口和分组。按用户用途举两三个当前能做的例子。只展示核对过的状态，别把整个工具表倒给用户。
- 有具体任务，用 `tool_search(mode="discover", queries=["用户要做的事"])`。可一次写最多 8 个步骤，同时找工具、技能、MCP 和子代理。已知名字用 `tool_search(tool_names=["工具名"])` 批量取参数。未预载的工具用 `tool_execute(tool_name=实际名称, arguments=参数对象)`。
- 按来源浏览用 `tool_search(mode="list", namespace="*")`，再传返回的 `plugin:插件名` 或 `mcp:服务名` 查成员。用 queries 过滤名称、分组和用途。用 group 按功能浏览，调用时用工具全名。
- 预置工具和偏好技能都可能只显示一部分。不要凭首屏缺少某项就说做不了。查不到时先核对拼写、分页、助手工具档位和权限。没有搜索入口时用现有工具，说明当前还缺什么，给最短的解锁步骤。不要声称已检查无法读取的状态。

## 按目标行动

| 用户目标 | 下一步 |
| --- | --- |
| “我现在在哪个页面”“下面这个按钮”“当前布局” | 用 `drifox_ui` 查看发起请求的窗口，按需查控件标识、焦点和位置。见 [desktop.md](references/desktop.md) |
| 修改发送方式、深色模式、字号、通知、插件参数 | `drifox_settings` 查准确字段和现值，`manage_settings` 按原值修改后验证。只问状态就只读。见 [desktop.md](references/desktop.md) |
| 查某个插件装没装、为何没生效 | `plugin_inspect(action="overview", query="插件名")`，再按返回 ID 查 detail。查宿主已注册接口用 capabilities |
| 改原窗口外观、制作 UI、加工具插件 | 查 `plugin_workspace` 和 [ui.md](references/ui.md)，继续制作。安装版可用随包指南、模板和试运行 |
| 找技能、设常用、取消常用、记住工作流程 | 已安装清单用 `manage_skill`，正文用 `skill`，常用项用 `manage_capabilities`。见 [skills.md](references/skills.md) |
| 查工具、连接外部应用、MCP 连不上 | `mcp_manage(action="list")` 核对状态，再按 [mcp.md](references/mcp.md) 完成原任务 |
| 每轮结束提醒、设置钩子 | 已开放 AI 接管时直接用 `manage_capabilities` 的 save，正常结束用 Stop。按 [mcp.md](references/mcp.md) 验证 |
| 软件崩溃卡顿、功能消失、日志、清理或重置 | [system-dirs.md](references/system-dirs.md) |
| 软件各部分的关系、设置和插件的分工 | [architecture.md](references/architecture.md) |
| 盘点供应商和模型、统一插件模型、新增子代理等级 | 先用 `drifox_settings(scope="models")`，见 [models.md](references/models.md) |
| 首次接入模型、API 地址、模型选择 | [models.md](references/models.md) |
| 历史会话、分支、引用、交接 | [sessions.md](references/sessions.md) |
| 团队模板、分工、任务板 | [teams.md](references/teams.md) |
| 项目约定、助手记忆、技能、设置搜索 | [customization.md](references/customization.md) |
| 命令行、续跑会话、逐行事件 | [cli.md](references/cli.md) |
| 回合改动与选择性恢复 | [harness.md](references/harness.md) |

专题用 `skill(name="drifox-help", reference="skills.md")` 读取。需要别的技能就接着加载和执行，已有正文直接使用。遇到授权、选择账号等必须用户完成的步骤，只请求缺的那一步，完成后继续原任务。

## 操作闭环

说明实际完成了什么、影响哪个范围、何时生效。把“支持”“已安装”“本轮可调用”和“执行成功”分开。工具返回的指引或草稿还需实际执行和验证。失败时给出具体原因、已排除项和下一步。版本相关先核对本机版本和插件状态，需要时查 [DriFox 发布记录](https://github.com/martin98-afk/DriFox/releases)。

## 硬停止仅适用于受限操作

缺少授权或用户明确要求只读时，停止相关写入，继续可做的核查。排障优先查状态和日志，先保留用户数据。不要为修小问题直接删除 sessions.db、app.config，或改写安装目录和内置技能。需要保留新经验时，按用户授权整理成用户技能。不要读取或索要密钥。
