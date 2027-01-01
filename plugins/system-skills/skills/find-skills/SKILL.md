---
name: find-skills
description: "按任务查找和使用 DriFox 现有技能，找不到时再查可导入的本机技能或外部技能。用户问有没有现成技能、怎么安装、收藏为常用或扩展能力时使用。Find and install agent skills."
metadata:
  short-description: "先查本机技能和工具，再按需导入或安装。设为常用、取消常用。"
---

# 查找和使用技能

1. 用户要完成任务，先按用途查 `tool_search(mode="discover", queries=["任务"])`。已有工具或 MCP 能完成就直接继续。已知技能名用 `manage_skill(action="list", query="名称或关键词")` 查本机清单，或直接用 `skill(name="技能名")` 读取。缺工具定义先用 tool_search 查准确名称，再用 tool_execute 调用。
2. 用户已有技能正文就直接执行。只问有哪些时，给出匹配项、用途和来源。需要在不同来源同名技能中选择时，用清单里的限定名。
3. 用户要加入常用时，若当前授权提供 `manage_capabilities`，用 pin、kind=skill、准确名称保存，再用 list 核验。取消常用用 unpin。用户手动选择的项目由用户调整。详见 `skill(name="drifox-help", reference="skills.md")`。
4. 本机其他应用已有技能，可以在「能力管理 → 技能 → 导入」勾选。明确要找外部技能时查 [外部技能检索](references/external.md)。只查询不安装，除非用户已要求安装。确认来源、安装位置和执行权限，安装后在 DriFox 复查。
5. 没有匹配技能也可以用现有工具继续。用户希望复用时调用 skill-creator，保存在当前实例的用户技能目录。
