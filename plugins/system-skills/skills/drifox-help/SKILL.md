---
name: drifox-help
description: 回答 DriFox 桌面应用和命令行的使用、设置和排障问题，包括首次接入模型、历史会话、团队任务板、工具与 MCP、项目指令和回合改动。适用于询问功能入口、行为或当前可用能力。
---

# DriFox 使用指南

按用户要完成的事选专题。用 `skill(name="drifox-help", reference="models.md")` 这样的调用读取正文，`reference` 取下表中的文件名。专题随系统技能分发，可从任意项目读取。

| 用户的问题 | 专题 |
| --- | --- |
| 第一次怎么开始聊天？自己的 API 地址填在哪？保存后怎么选不到模型？ | [models.md](references/models.md) |
| 以前的聊天去哪了？怎么从某一轮分支、引用旧对话或接着交接文档工作？ | [sessions.md](references/sessions.md) |
| 怎么用团队模板？任务分给了谁？为什么看不到团队任务板？ | [teams.md](references/teams.md) |
| 这个对话能用哪些工具？怎样连接 MCP、按需搜索或排查授权和执行失败？ | [mcp.md](references/mcp.md) |
| 项目约定写在哪？何时用助手、记忆或技能？技能怎么启用？ | [customization.md](references/customization.md) |
| 从终端怎么提问、续跑会话或读取逐行事件？ | [cli.md](references/cli.md) |
| 怎么查看一轮对话改了哪些文件、把选定文件恢复到回合开始时？ | [harness.md](references/harness.md) |

回答「怎么用」时，给出用户所在界面的入口、要做的操作和可见结果。回答「我现在能用吗」时，依据当前对话的工具表、所选模型、团队成员身份或对应连接状态；只检查与问题有关的一项。无法看到该状态时，给出用户能在界面上核对的位置。用户已要求执行具体操作时，继续完成该操作，遇到用法疑问再查相应专题。

涉及「最新版」「升级后入口变了」时，按用户安装的版本核对项目发布记录。若界面与专题不同，先核对版本和提供该入口的插件是否启用。回答时注明依据的版本或当前观察到的状态。[DriFox 发布记录](https://github.com/martin98-afk/DriFox/releases)
