---
name: drifox-dev
description: "DriFox 仓库开发与调试。用于主程序、插件、真实窗口测试、渲染与性能排查、构建和代码维护。支持隔离启动、Qt 手势回放、Windows 窗口逐帧录制，以及内存和滚动前后对照。"
---

# DriFox 开发技能（drifox-dev · 有状态 · 渐进式披露）

源码版验证草稿和附件、临时会话、设置搜索或侧栏会话搜索时，优先调用 `ui_selftest` 一次运行全部场景，或指定 `case` 为 `draft`、`temporary`、`settings`、`history`。读取返回的 `status` 和 `cases` 判断结果，失败时查看 `directory` 下的截图和日志。工具不可用时可在待测仓库运行 `python -m tools.ui_selftest`。工具测试的是宿主源码目录，验证其他工作树时在对应目录运行命令行。

其他场景要启动独立测试窗口、复现鼠标操作、保存截图、录制或回放，直接从[真实窗口调试手册](references/window-debugging.md)选一个 pytest 节点。每次运行由夹具创建临时数据目录。手测用 `main.py`，回归用例由 pytest 构建真实窗口。

## 0. 工作区状态

已有任务需要接续时，在仓库根目录执行下列命令读上次焦点与决策。要核对当前分支、提交和未提交内容，直接查看 Git；需要保留本次状态时再刷新快照。

```powershell
$devScripts = 'plugins/system-skills/skills/drifox-dev/scripts'
& .\.venv\Scripts\python.exe "$devScripts/state_manager.py" show --summary
& .\.venv\Scripts\python.exe "$devScripts/snapshot_project.py" --no-network
```

## 1. 按任务选择资料

涉及多个现象时，先从能重现用户操作的入口着手。

| 用户说 | 类型 | 第一步 | 必读 references |
|--------|------|--------|-----------------|
| 加功能 / 做新东西 / 设计某某 | 新功能 | `brainstorming` | `scenarios.md` §一 |
| 改架构 / 拆分模块 / 重命名 | 新功能 | `brainstorming` | `scenarios.md` §五 |
| 不工作 / 报错 / 挂了 / 回归 | Bug | `diagnose` | `scenarios.md` §二 |
| **卡 / 慢 / 卡死 / 内存涨 / 白屏** | 性能 | `diagnose` + **先建基线** | `perf-playbook.md` |
| **崩溃 / 闪退 / 黑屏 / 0xC0000005** | 崩溃 | `diagnose` + 先取 dmp | `perf-playbook.md` §四 |
| **渲染 / 流式输出 / 滚动跳变 / 空白卡片 / 骨架屏 / WebView** | 渲染 | 直读 | `rendering-pipeline.md` |
| 启动测试窗口 / 操作 / 截屏 / 录制 / 回放 / 拖动卡顿 | 真窗口调试 | 复现同一手势 | [window-debugging.md](references/window-debugging.md) |
| 加 UI / 卡片 / 主题 / 设置项 | UI | 直读 | `dev-ui.md` |
| 写插件 / 加工具 / 加命令 / 加 provider | 插件 | `plugin-creator` 技能 | `dev-tools-hooks.md` |
| UI 插件（浮动卡 / 渲染器 / 消息元素 / 欢迎 tab） | UI 插件 | `ui-plugin-creator` 技能 | — |
| 改 Agent / 改 Skill | 组件 | 直读 | `dev-agent-skill.md` |
| 跑测试 / 打包 / 发版 / 提 PR | 工程化 | 直读 | `testing-build.md` |
| 定位要改的文件 / 看架构 | 查阅 | 直读 | `architecture.md` |
| 命名 / 格式 / 提交 / 行尾 | 规范 | 直读 | `conventions.md` |
| 多窗口 / 信号槽 / 热更新 / 注册表 | 模式 | 直读 | `patterns.md` |
| 似曾相识的坑 / 想看别人踩过什么 | 查阅 | 直读 | `known-pitfalls.md` |
| 查 state / 改偏好 / 录决策 | 元操作 | 直读 | `state-reference.md` |

> ⚠️ **Bug 不走 brainstorming**。`diagnose` 的第一阶段是构造能跑能验证的反馈循环，没复现前不要碰代码。
> ⚠️ **改渲染/滚动前先读 `known-pitfalls.md`**：这条链路的坑已踩过 20+ 次，重复踩是纯浪费。

---

## 2. 六条硬规则（所有任务都适用，违反必返工）

1. **只改任务范围文件**。不顺手重构相邻代码、不顺手改格式、不顺手删死代码。每行变更要能追溯到请求。
2. **写文件保行尾**。Windows 下裸 `open(p,"w")` 会把 `\n` 转成 `\r\n`，一次误写 = 整文件行尾翻转 = 真实 diff 被淹没。用 `tools/eol_guard.py` 的 `write_text_keep_eol`；提交前 `python tools/eol_guard.py check`。
3. **禁止使用 QFW（QFluentWidgets）及其变体**，包括安装、内嵌和兼容回退。宿主用 PyQt5 与 DriFox UI，插件从 `drifox_zero.sdk` 取控件。**UI 只在主线程动**。后台线程一律走 Qt signal → 主线程 slot；不要在工作线程直接 `widget.xxx()`。
4. **QObject 生命周期**：跨线程析构会 0xC0000005。线程退出用协作式取消 + `quit()` + `wait()` 真正结束后再丢引用，`deleteLater` 挂在 `finished` 上。
5. **中文输出**：注释 / 文档 / 日志 / 提交 summary 用中文；代码符号英文。
6. **文档同步**：功能 / 配置 / 目录 / 命令变化必须同步 README / CHANGELOG / 相关 docs，否则视为不完整提交。

---

## 3. references/ 索引（按需加载，唯一允许全量读的是本文件）

| 文件 | 何时读 |
|------|--------|
| `architecture.md` | 看架构 / 目录 / 插件化契约 / 定位文件 |
| `rendering-pipeline.md` | 消息渲染、流式、滚动、WebView、骨架屏、图表 |
| [window-debugging.md](references/window-debugging.md) | 隔离启动 / 窗口截图与录像 / 手势回放 / 输入与合成帧 / 静置 CPU 与内存对照 |
| `perf-playbook.md` | 卡顿 / 内存 / 崩溃 / 线程与 Qt 生命周期 / 性能基线 |
| `known-pitfalls.md` | 开工前扫一眼同类坑；收工后往里加 |
| `dev-ui.md` | 通用 UI / 卡片 / 主题 / 设置项 |
| `dev-tools-hooks.md` | 工具注册 / Hook / 权限 / MCP |
| `dev-agent-skill.md` | Agent / Skill / 插件清单 |
| `testing-build.md` | 测试 / Lint / 打包 / 发版 / 提 PR |
| `conventions.md` | 命名 / 风格 / 提交 / 行尾 |
| `patterns.md` | 注册表 / 多窗口 / 热更新 / 信号槽 |
| `scenarios.md` | 具体场景流程（新功能 / 修 Bug / 重构 / 发版） |
| `state-reference.md` | state.json 字段与 CLI |

---

## 4. 核心不变项

| 项目 | 值 |
|------|-----|
| 项目 | DriFox（飘狐） · github.com/martin98-afk/DriFox |
| 技术栈 | Python 3.14+ / PyQt5 + DriFox UI / Servo WebView |
| 包管理 | uv（`uv sync --all-groups`）；也有 pyproject + pip 兜底 |
| 入口 | `main.py`（GUI）/ `cli.py` |
| 主分支 | `dev`（发布分支 `main`） |
| 工作目录 | 当前 DriFox 仓库根目录（示例命令从这里执行） |
| 关键文档 | `AGENTS.md`、`README.md`、`CHANGELOG.md`、`CONTRIBUTING.md` |

文件行数、版本和工作区状态会随开发变化。查看当前源码或 Git；需要跨会话追踪时记录到快照。大型窗口组件已有 `plugins/qt_frontend/widgets/modules/` 和 `plugins/conversation_engine/core/` 协作模块，可先检索现有职责归属。

---

## 5. 与子技能衔接

```
drifox-dev（本技能 = 项目约定 + 状态 + 分派）
  ├─ 新功能      → brainstorming → writing-plans → 实现 → code-reviewer
  ├─ Bug/崩溃/性能 → diagnose（6 阶段）→ tdd（回归测试）→ code-reviewer
  ├─ 插件        → plugin-creator（11 类组件）/ ui-plugin-creator（UI 扩展点）
  └─ 大改收尾    → code-reviewer（对照原计划 + 本技能规范）
```

---

## 6. 接续或移交任务

从仓库根目录运行。按需保存焦点、实测坑点或技术决定；临时调试窗口的输出放在本次录制目录。

```powershell
$devScripts = 'plugins/system-skills/skills/drifox-dev/scripts'
$py = '.\.venv\Scripts\python.exe'
& $py "$devScripts/state_manager.py" focus --task "定位长历史拖动" --module main_widget
& $py "$devScripts/state_manager.py" show --summary
& $py "$devScripts/state_manager.py" --help
```

坑点库 50 条上限，**满了先归档**：把最老的、已沉淀进 `known-pitfalls.md` 的条目删掉再写新的。
