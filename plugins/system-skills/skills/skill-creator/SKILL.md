---
name: skill-creator
description: 把已经跑通的流程或参考案例整理成 DriFox 技能。用于用户要求创建、修改自建技能、记住操作步骤或把一个任务做成可重复使用的技能时。
metadata:
  short-description: "把有效工作流程保存为 DriFox 用户技能，重新查找、加载验证并按需设为常用。"
---

# Skill Creator

用户要求把经验固化为技能时，已有任务记录就用它作为示例。先查相近技能，优先更新用户指定的自建版本。

## 在 DriFox 创建和验证

1. 用 `manage_skill(action="list", query="关键词")` 找现有技能。缺工具时用 tool_search 查询，参考案例可选，目标清楚就继续。
2. 全局用户技能用 `manage_skill(action="create", name="英文短名")` 获取当前实例路径和模板，修改用 modify。指引不会写文件。按返回路径用写入工具创建 SKILL.md，保留 `agent_created: true`，不要改系统技能或用户手工维护的文件。
3. 用 list 查准确名称，再通过 `skill(name="技能名")` 加载，验证引用材料和至少一个典型任务。若工具返回拒绝或提示需要刷新，按实际状态说明，不宣称已经生效。
4. 只在用户要求常用时用 `manage_capabilities` 的 pin 和 kind=skill，随后 list 核对，新对话生效。详细流程见 `skill(name="drifox-help", reference="skills.md")`。

## 设计工作流程

- 根据用户实际说法写 description，包含做什么和何时触发。技能说明会用于搜索。metadata 里的 short-description 适合写成一句简短提示，供偏好技能清单使用。
- 从已经成功的任务里提取输入、操作步骤、决策条件、失败时怎么办、如何验收。用户给了参考技能时，分析它的结构，保留适合本任务的部分。
- 需要工具时写清用途和查找方式，工具名称和参数以当前目录为准。用公开接口，别把个人绝对路径、密钥、临时连接状态或某次授权存进技能。
- 简单流程只需 SKILL.md。长说明放在 references/，只有重复执行且适合自动化的步骤才需要 scripts/。用户只要一次性完成任务时，无需创建技能。

## 示例

用户说“把刚才按项目汇总周报的流程记下来”。先确认本次周报实际取数和分组方式。取得创建指引后，可以这样写正文。

```markdown
---
name: weekly-report
description: 按项目整理一周工作进展。用户要生成项目周报、汇总本周交付或列出未解决事项时使用。
agent_created: true
---

# 项目周报

1. 按用户指定的日期和来源收集记录。缺数据时标明范围，请用户补充缺失的来源。
2. 按项目合并重复事项，每项保留来源。分列已交付、进行中和阻塞事项。
3. 核对日期、项目和交付状态，输出可直接复制的周报。只有用户要求发送且收件人明确时才发送。
```

验证时试“整理这周各项目交付情况”，再用“给我周报模板的配色建议”检查是否会误触发。检查实际加载到的正文和路径，避免读到其他来源的同名技能。

## 自检清单

生成完技能后逐项检查：

- [ ] description 写清用户会说的触发场景
- [ ] SKILL.md 主体 ≤100 行
- [ ] 无时间敏感信息
- [ ] 术语一致
- [ ] 有具体示例
- [ ] 引用层级 ≤1（只引用直接子文件）

## 相关资源

| 文件 | 用途 |
|---|---|
| [`references/ANALYSIS-METHOD.md`](references/ANALYSIS-METHOD.md) | 如何分析参考技能，提取设计模式 |
| [`references/DESIGN-PATTERNS.md`](references/DESIGN-PATTERNS.md) | 优秀技能的设计模式清单 |
| [`references/SKILL-STRUCTURE.md`](references/SKILL-STRUCTURE.md) | 技能文件结构规范详解 |
| [`examples/GENERATION-GUIDE.md`](examples/GENERATION-GUIDE.md) | 示例技能结构参考 |