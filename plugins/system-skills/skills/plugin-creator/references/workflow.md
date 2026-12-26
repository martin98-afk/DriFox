---
description: 插件开发完整流程：从需求澄清到 Scaffold、迭代循环、版本管理、发布
---

# 开发工作流

> 完整的插件开发生命周期指引。承接自 SKILL.md §4（已瘦身至路由面）。

---

## 阶段一：需求澄清

从「插件扩展」进入的 UI 试制直接读 `ui-plugin-creator/references/create-and-preview.md`，跳过通用需求文档。用户只给一句话时用 question 询问一个影响体验的选择，做完首个互动就提交试用。

其他插件需求不明确时，先用 `brainstorming` 技能。

```
用户说"做个 xx 插件"
  ↓
brainstorming 技能
  ↓
产出：需求文档、功能清单、边界定义
  ↓
确定需要哪些组件（commands / agents / skills / hooks / mcp / lsp / themes / ui
                 / tools / providers / team_templates）
```

UI 插件先读 `ui-plugin-creator/references/create-and-preview.md`。采用用户选好的位置、制作方式和引用中的试制工作区。试制时只修改 work 下的副本，使用 --stage 提交试用，下面所有安装步骤都交给灵感位里的用户确认操作。一起做时给用户有实际差异的选择，展示能运行的初版，再让用户决定保留或改一处。明确要求直接制作时跳过选择。

---

## 阶段二：Scaffold（四步）

1. 确认开发目录和目标宿主实际使用的插件根。新建 UI 卡片和窗口先用 ui-plugin-creator 的 scripts/scaffold_ui.py，已有插件跳过生成。其他组件优先从本技能 `examples/` 或 `ui-plugin-creator/examples/` 复制最接近的骨架（包括隐藏目录），也可直接建目录。先在临时目录验证，无需下载模板。
2. 写 `.drifox-plugin/plugin.json`，`name` 与目标目录同名，填写说明、版本、`api_version: 2`、最小 `capabilities` 和实际组件。见 `references/manifest.md`。
3. 移除不需要的入口，替换所有示例名称，检查清单、依赖和安装脚本。原生 UI 只使用 PyQt5 和公开 SDK，遵守主技能的禁用依赖规则。
4. 实现组件，运行 `scripts/check_plugin_imports.py <插件目录>`，按 `testing.md` 验证。只在任务包含安装或运行时调试时将插件放入实际插件根。

---

## 阶段三：开发

按组件类型分派，开发顺序建议：

```
① Manifest（plugin.json）→ 定义插件身份
② Commands（如果有）→ 用户入口优先
③ Skills（如果有）→ AI 行为定义
④ Agents（如果有）→ 角色定义
⑤ Hooks（如果有）→ 后台行为
⑥ MCP / LSP（如果有）→ 运行时扩展
⑦ Themes（如果有）→ 视觉呈现
⑧ UI（如果有）→ 调用 ui-plugin-creator
⑨ Tools / Providers / Team Templates（如果有）→ 见 components.md 对应章节
```

每个组件开发完后即时测试。

---

## 阶段四：迭代循环

```
修改文件 → DriFox watchfiles 热更新（1-3 秒） → 测试效果 → 再改
```

- **commands** 和 **skills** 修改后立即生效
- **hooks** / **mcp** / **lsp** 修改后可能需要重启 DriFox
- **themes** 修改后用 `/theme <name>` 切换查看
- **ui** 修改后卡片自动重新加载
- 用 `/plugin-marketplace` 查看已安装插件状态（启/禁/卸）

热更新延迟明细见 references/testing.md。

---

## 阶段五：测试与发布

1. 本地热更新测试 + `validate_plugins.py` → 见 references/testing.md
2. Fork → PR 上架官方市场 → 见 references/publishing.md

**发布前置清单**（逐项确认，缺一项就别 push）：

- [ ] `plugin.json` 的 `version` 已按变更类型升（新增功能 minor / 修复 patch）
- [ ] `validate_plugins.py` 通过；tarball 通道插件的版本不一致报错已确认由 CI 回填
- [ ] `marketplace.json` 已由 `generate_marketplace.py` 重生成（或明确交由 CI 回填）
- [ ] 代码改动与版本改动都已 commit，无遗留本地提交
- [ ] 运行时副本与源码仓一致（见下节）

**双仓与运行时副本**：插件源码通常在独立仓库（`~/.drifox/workspaces/DriFoxPlugins/plugins/<name>`），主仓 `.drifox/plugins/<name>` 是运行时副本且常被主仓 `.gitignore` 忽略。改已安装插件必须同时落到两处，否则本机热更新用的是旧副本，`git status` 也看不见插件改动。macOS 实测只有这两处；`~/Library/Application Support/Drifox/plugins/` 属 Windows 口径，落地前用 `find` 复核，不要照抄路径。

---

## 版本管理（SemVer）

```jsonc
// 开发阶段：0.1.x
"version": "0.1.0"

// 首次发布：1.0.0
// 遵循 SemVer：major.minor.patch
// 破坏性变更 → 升 major
// 新增功能   → 升 minor
// Bug 修复   → 升 patch
```

每次修改后记得更新 `plugin.json` 的 `version` 字段（CI 会校验一致性）。

---

## 决策矩阵

| 插件类型 | 建议组件 | 参考插件 |
|---------|---------|---------|
| 代码工具插件 | commands + skills | `code-reviewer`、`git-workflow` |
| 语言增强插件 | skills + hooks | `python-pro`、`frontend-pro` |
| UI 仪表板插件 | ui | `context-usage-stats`、`git-dashboard` |
| 自动化工作流 | hooks + commands | `evolver`、`hookify` |
| 工具/服务商插件 | tools / providers | `win-powershell`、system-providers |
| 团队协作插件 | team_templates + agents | system-team-templates |
| 完整插件 | 全部 | `example-plugin` |
