---
name: drifox-help
description: 回答 DriFox 桌面应用自身的用法与设置问题，包括 MCP、工具发现、技能、助手和项目指令。
---

# DriFox 使用手册

根据用户的问题，用同一个 `skill` 工具读取对应专题。参考页随内置技能库分发，切换工作目录后仍然可读。

- 脚本运行、续跑、会话分叉、回合差异或恢复文件，读取 `skill(name="drifox-help", reference="harness.md")`。
- 连接器、工具太多、模型找不到工具、授权或断线，调用 `skill(name="drifox-help", reference="mcp.md")`。
- 如何教助手遵守项目约定、复用操作步骤、选择助手或技能，调用 `skill(name="drifox-help", reference="customization.md")`。

用户问「我现在能用哪些」时，结合本次对话的工具和连接状态作答。工具表只有搜索入口时，先用 `tool_search` 搜所需工具，再根据返回的参数调用。用户仅咨询设置时，读取状态即可。
