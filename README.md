<p align="center">
  <img src="images/readme/drifox.webp" width="100%" alt="DriFox · 橙色的飘狐跃过群山，追向一颗星">
</p>

<h1 align="center">飘狐桌面 AI 工作台</h1>

<p align="center">
  接入自己的模型，让 AI 助手或智能体团队读代码、改文件、跑测试。<br>
  跟进每项任务，逐个文件审查改动。
</p>

<p align="center">
  <a href="https://github.com/martin98-afk/DriFox/releases"><strong>下载</strong></a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#四种对话模式">对话模式</a> ·
  <a href="#核心组件">核心组件</a> ·
  <a href="#智能体基准测试">Benchmark</a> ·
  <a href="#从源码运行">源码运行</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="images/readme/workspace-dark.webp">
    <img src="images/readme/workspace-light.webp" width="100%" alt="飘狐工作台，左侧按项目整理会话，右侧在回复下方展开本轮更改的三个文件和增删行数">
  </picture>
</p>

<p align="center"><sub>DriFox 实际界面 ·「星野相册」为示例项目</sub></p>

## 快速开始

在 [Releases](https://github.com/martin98-afk/DriFox/releases) 下载桌面版，安装包已包含 Python 和 Servo 网页宿主。版本变化见[更新日志](CHANGELOG.md)。

| 平台 | 安装方式 |
| --- | --- |
| Windows x64 | 运行 `.exe` 安装程序 |
| macOS Apple Silicon | 打开 `.dmg`，将应用拖入「应用程序」 |
| Linux x86_64 | 解压 `.tar.gz`，运行 `Drifox/Drifox` |

Linux 打包及兼容性排查见 [Linux 发行包检查](docs/plugins/ui-workspace.md#linux-发行包兼容性检查)。

1. **接入模型。** 在首次引导或系统设置中点「添加供应商」，填入 API Key，或按页面提示登录。使用 OpenAI 兼容服务时，选「自定义供应商」，填写 API URL 并启用目标聊天模型。[模型配置与排错](plugins/system-skills/skills/drifox-help/references/models.md)
2. **打开项目。** 在项目菜单点「新建项目」，添加代码所在的文件夹。可以同时添加前端、服务端和文档目录，工具默认在主工作区运行。
3. **开始对话。** 在输入框下方选择模型，输入 `@` 可以引用项目文件或旧会话。试着让助手带你熟悉仓库。

> 找到这个项目的启动入口和测试命令。列出你读过的文件，标明每条命令的出处。先不要改文件。

打开输入框下方的「工具权限」，可以把写文件、执行命令等操作设为「询问用户」或「直接拒绝」。

> [!IMPORTANT]
> 开启账户云同步会把供应商配置和 API Key 上传到你的私有仓库。选择「密码加密」时上传密文，选择「系统钥匙串」或「不加密」时上传明文。

## 四种对话模式

**先用单会话。** 需要独立复核时派子代理，多个模块能分开交付时另开会话，需要跟踪负责人、审批和交接时组建团队。

| 模式 | 怎么协作 | 在「星野相册」里试试 |
| --- | --- | --- |
| **单会话** | 直接发消息，在同一段对话里定位、修改和验证。 | 只用当前会话，修复取消最后一张收藏后列表不刷新的问题，并补一个测试。 |
| **多子会话** | 主会话用 `subagent` 派出[子代理](docs/plugins/subagents.md)，收回结果后汇总。点回信右侧的「子会话」可以查看过程和追问。 | 派两个子代理独立审查收藏功能，一个找状态同步问题，一个找漏测的边界。汇总能复现的问题。 |
| **多线程会话** | 用 `create_thread` 另开普通会话，每个会话都有独立历史，可在侧栏继续聊。主会话能等待并读回结果。 | 另开两个独立会话，分别改筛选组件和导出模块。你负责集成测试，等两边完成再验收。 |
| **[智能体团队](#团队协作)** | Leader 分派任务、处理成员的工具权限请求。成员能直接通信，共用任务板。 | 让团队实现「只看收藏」，由另一名成员独立审查，结果记到任务板。 |

多线程会话默认共用当前目录。并行改代码时，先把文件分给不同会话，避免相互覆盖。需要隔离改动，可以要求从当前 Git `HEAD` 创建独立工作树。[查看四种模式的实测对比](#四种模式实测)

### 团队协作

在输入框发送 `/team --load=default-team` 加载[内置团队](plugins/system-team-templates/team_templates/default-team.yaml)，再把需求发给 `leader`。默认由 `plan` 梳理方案、`build` 写代码、`review` 只读审查。

> 给相册加一个「只看收藏」开关，切换相册时保留选择。请先梳理现有逻辑，再实现功能、补充测试。让另一位成员独立审查，特别检查取消最后一张收藏后会发生什么。

一支团队在侧栏占一个入口。点「成员」切换对话，也可以从来信直接进入发件人的会话。每位成员的模型、工具权限和草稿各自独立。打开「团队任务板」查看负责人和进度。完成后右键侧栏的团队入口，选择「解散团队」。

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="images/readme/tasks-dark.webp">
    <img src="images/readme/tasks-light.webp" width="100%" alt="星野相册的团队任务板，规划和实现已经完成，测试与审查正在进行，负责人分别是 build 和 review">
  </picture>
</p>

<details>
<summary><strong>展开消息泳道，看看谁提出了补测要求</strong></summary>

在「消息泳道」里，`review` 提醒 `build` 补测空状态，随后收到了 `build` 的确认。点开带任务编号的消息，还能回到关联任务。

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="images/readme/timeline-dark.webp">
    <img src="images/readme/timeline-light.webp" width="100%" alt="团队消息泳道，按时间展示 leader 派单、plan 提供方案，以及 review 和 build 沟通补测的过程">
  </picture>
</p>

[切换成员与恢复历史团队](plugins/system-skills/skills/drifox-help/references/teams.md) · [任务依赖、认领和交接](plugins/team-board/README.md)

</details>

## 会话分支与文件恢复

**想试另一种方案？** 在某条回答下方点「分支」，就能从这一轮开始讨论「让每个相册分别记住筛选条件」。分支会复制截至该轮的对话历史，原会话和磁盘文件保持原样。[会话搜索、引用与交接](plugins/system-skills/skills/drifox-help/references/sessions.md)

**想撤回文件改动？** 在 Git 项目中，先打开「工作目录 → 回合改动」，勾选「记录后续回合」。之后可以选中某一轮，预览差异，把选中的文件恢复到该轮开始时的状态。

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="images/readme/changes-dark.webp">
    <img src="images/readme/changes-light.webp" width="100%" alt="回合改动页，左侧选择 src/stores/album.ts，右侧预览收藏筛选的代码差异，底部可以恢复所选文件">
  </picture>
</p>

快照也会记录同一时段其他程序对工作树的改动。若所选文件后来又被修改，恢复会中止。[查看快照范围与限制](plugins/system-skills/skills/drifox-help/references/harness.md)

## 让助手熟悉你的项目

| 想做的事 | 在哪里设置 |
| --- | --- |
| 让助手遵循仓库约定 | 把测试命令、可修改的目录和代码规范写进 `AGENTS.md`，在助手中心开启「项目笔记」。[项目指令与记忆](plugins/system-skills/skills/drifox-help/references/customization.md) |
| 复用团队的工作步骤 | 在 `.drifox/skills/<技能名>/SKILL.md` 保存流程，启用项目技能后用斜杠选取。[编写技能](plugins/system-skills/skills/skill-creator/SKILL.md) |
| 连接外部工具 | 在「能力管理 → MCP」配置服务。助手可按任务搜索工具、获取参数，执行时仍会检查权限。[工具发现与授权](plugins/system-skills/skills/drifox-help/references/mcp.md) |
| 扩展桌面或接入新服务 | 通过插件添加工具、设置页、侧栏入口或消息平台。[插件开发](plugins/system-skills/skills/plugin-creator/SKILL.md) · [界面扩展](docs/plugins/ui-slots.md) · [消息网关](docs/plugins/gateway-platforms.md) |

找不到某个入口时，在对话里输入 `/drifox-help`，或直接查阅[内置使用指南](plugins/system-skills/skills/drifox-help/SKILL.md)。

## 核心组件

<table>
  <tr>
    <td align="center" width="112">
      <a href="drifox-zero/README.md"><img src="drifox-zero/assets/logo.svg" width="76" alt="drifox-zero"></a>
    </td>
    <td>
      <strong><a href="drifox-zero/README.md">drifox-zero</a> · Python 插件引擎</strong><br>
      让插件通过服务协作，管理依赖、热更新和卸载。比如提供文件搜索的插件更新后，依赖它的插件会自动接入新服务。可独立嵌入其他 Python 3.14+ 项目，运行时只依赖标准库。
    </td>
  </tr>
  <tr>
    <td align="center" width="112">
      <a href="fox-runtime/README.md"><img src="fox-runtime/assets/logo.svg" width="72" alt="Fox Runtime"></a>
    </td>
    <td>
      <strong><a href="fox-runtime/README.md">Fox Runtime</a> · 智能体运行时</strong><br>
      在一次对话中调度模型请求、工具调用、重试和续接，记录每一步的上下文用量与执行结果。DriFox 桌面端和命令行都可以选用，也可以独立接入自己的模型和工具，无需 PyQt 或特定模型 SDK。
    </td>
  </tr>
</table>

## 智能体基准测试

### 六个智能体对比 · 12 道通用难题

2026-12-28，六个智能体在同一台 Mac 上通过 Command Code 使用 **DeepSeek V4.1 Flash**，完成作品授权审核、候补重放、交叉证词推理、动态备货等 12 道非编程题。每题只有一组输入，交付文件通过全部检查才算全对。首次未全对可另开会话复核一次，只保留原始资料和自己的交付文件，不提供分数或错误提示。

**Fox Runtime 的模型请求最少，Pi 最快、用量最低。** 两者最终都通过 12 题。Fox 少用 9 次模型请求，Pi 少用 245.1 秒和 299,270 token。

| 智能体 | 首次全对 | 最终全对 | 交付轮数 | 模型请求 | 累计耗时 | 总 token |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Pi | 11/12 | 12/12 | 13 | 107 | **20 分 09 秒** | **1,275,249** |
| **Fox Runtime** | 11/12 | 12/12 | 13 | **98** | 24 分 14 秒 | 1,574,519 |
| Codex | 11/12 | 12/12 | 13 | 197 | 44 分 34 秒 | 4,526,370 |
| Claude Code | 10/12 | 12/12 | 14 | 468 | 93 分 36 秒 | 17,024,651 |
| HanaAgent | 11/12 | 11/12 | 13 | 162 | 31 分 51 秒 | 4,576,933 |
| DSH | 9/12 | 11/12 | 15 | 153 | 34 分 00 秒 | 2,974,534 |

每次用户发起的任务或复核算一轮交付。模型请求包含主对话和辅助请求。耗时与 token 累计首次交付和复核，含最终未通过的题目。Fox 通过 DriFox 无界面后端运行，使用内置工具和 Hook，未加载个人配置。

<details>
<summary><strong>每题 10 次模型请求内全对 · Fox 10 题，Pi 8 题</strong></summary>

下表统计各请求次数内已经完整做对的题数。复核从首次交付的请求数接着算。各列均在任务结束后统计，运行时允许继续推理。

| 智能体 | ≤5 次 | ≤10 次 | ≤15 次 | ≤20 次 | ≤40 次 | 最终全对 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Fox Runtime | 3 | 10 | 12 | 12 | 12 | 12 |
| Pi | 1 | 8 | 12 | 12 | 12 | 12 |
| HanaAgent | 0 | 6 | 8 | 10 | 11 | 11 |
| DSH | 0 | 6 | 9 | 10 | 11 | 11 |
| Codex | 1 | 3 | 7 | 9 | 12 | 12 |
| Claude Code | 0 | 0 | 2 | 3 | 10 | 12 |

</details>

Fox、Codex、DSH 各有一次中断，均未交付文件且缺少完整用量回执。上表采用同题补测结果。若把中断计入首次失败，三者分别通过 10/12、10/12、8/12。并发和网络会影响耗时。

[逐题成绩与测试方法](benchmarks/harness/FRONTIER.md) · [含中断的全部开销](benchmarks/harness/FRONTIER.md#中断与统计口径) · [原始回执与交付文件](benchmarks/harness/frontier-six-20261228.jsonl)

### 通用助理场景对比

**[通用助理实测 · Fox Runtime 与 Pi](benchmarks/harness/GENERAL_SCENARIOS.md)**　两端使用 DeepSeek V4.1 Flash，覆盖跨时区对账、调班、邮件核对、双语通知和多轮文档修订等 20 种非编程场景。双方均通过 29/30。高难组中，Fox 和 Pi 分别通过 20/20、19/20，其中 5 次模型请求内全对的有 14 题和 8 题。在双方都通过的 19 个高难样本上，Fox 少用 8 次模型请求，累计多用 26.3 秒和 41.0% 的 token。[逐题结果和测试方法](benchmarks/harness/GENERAL_SCENARIOS.md) · [原始回执与交付文件](benchmarks/harness/fox-scenarios-20261228.jsonl)

### 四种模式实测

2026 年 12 月 27–28 日使用 **CodeBuddy HY 4 Flash Free**（配置名 `hy4flash-free`，服务端回执 `hy4-flash-free`）。四种模式通过 DriFox 桌面端离屏运行，分别做邮件投递回放、跨期对账、升级规划、事故复盘和回归测试设计。每题两轮，每轮 32 项隐藏验收，每种模式共 10 次任务。

| 模式 | 五题得分 | 全对并完成 | 平均耗时 | 平均 token 下限 |
| --- | ---: | ---: | ---: | ---: |
| 单会话 | 285/320 | **6/10** | **187 秒** | 169,999 |
| 多子会话 | 268/320 | 4/10 | 286 秒 | 685,718 |
| 多线程会话 | 224/320 | 5/10 | 362 秒 | 551,846 |
| 智能体团队 | **289/320** | 3/10 | 329 秒 | 463,035 |

**单会话平均最快，团队总分比单会话高 4 分。** 只看前四题，单会话以 248 比 241 领先团队。加入测试设计后排名互换。多子会话在这道开放题上表现最好，两轮各发现 25/32 种缺陷，其中 22 种两轮都能发现。

<details>
<summary><strong>三个文件可以分开做时，结果如何？</strong></summary>

另测一轮，把邮件回放、对账和升级规划分成三个文件，共用一次任务的时间和请求预算。每个模块 32 分。

| 模式 | 三文件得分 | 耗时 | token | 结束状态 |
| --- | --- | --- | --- | --- |
| 单会话 | 77/96 | 218 秒 | 367,032 | 正常收尾 |
| 多子会话 | 36/96 | 257 秒 | ≥806,786 | 上游限流 |
| 多线程会话 | 93/96 | 295 秒 | 760,087 | 正常收尾 |
| 智能体团队 | 48/96 | 251 秒 | ≥871,164 | 用尽 65 次请求 |

多线程把三个模块分别交给主会话和两个独立会话，得分最高。单会话最快。默认团队由 `build` 写文件，`review` 只读审查，本轮未交付对账文件。多子会话的分数取自限流前已保存的文件。第二轮起始请求即返回 HTTP 429，整轮未计分。

</details>

每次最多 420 秒、65 次模型请求。按最后保存的文件计分。「全对并完成」还要求按指定方式协作，请求正常返回且无需人工审批，在限时内收尾。五题平均耗时从发送起算，耗时与用量都计入失败和两次补测的开销。部分请求缺少用量，平均 token 只列已知下限，向下取整。每题只跑两轮，结果仅代表本次配置。

[评测方法与结论](benchmarks/harness/CHALLENGES.md) · [五题成绩与交付文件](benchmarks/harness/team-challenges-20261227.jsonl) · [三文件成绩与交付文件](benchmarks/harness/team-project-20261227.jsonl) · [运行基准](benchmarks/harness/challenge_run.py) · [短任务对照](benchmarks/harness/TEAM_MODES.md)

### 不同智能体对比

六个智能体在同一台 Mac 上使用 **DeepSeek V4.1 Flash** 挑战五道工程题，每题 32 项隐藏验收。首次交付未全对时，可保留文件、另开会话再试两次。分数取最后一次交付，耗时和 token 累计所有尝试。

**五题总成绩** · DSH 和 Claude Code 各通过 159 项，Fox Runtime 通过 158 项。分差全部来自第五题。智能体需要用不超过 100 个事件设计回归测试，找出邮件队列中的 32 个隐藏缺陷。

| 智能体 | 验收通过率 | 主对话轮数 | 累计耗时 | 总 token |
| --- | ---: | ---: | ---: | ---: |
| DSH | 159/160（99.4%） | 67 | 56 分 24 秒 | 4,390,789 |
| Claude Code | 159/160（99.4%） | 255 | 76 分 04 秒 | 26,069,812 |
| **Fox Runtime** | **158/160（98.8%）** | **100** | **42 分 43 秒** | **6,027,526** |
| Pi | 157/160（98.1%） | 69 | 34 分 01 秒 | 3,182,762 |
| HanaAgent | 157/160（98.1%） | 83 | 30 分 56 秒 | 3,153,918 |

Codex 的第五题在第二次尝试时中止，未列入总榜。主对话轮数按带有工具定义的模型请求统计，一轮可调用多个工具。总 token 包含辅助请求、缓存命中和推理用量。

<details>
<summary><strong>四题全对的六端对比 · Pi 用了 23 轮，DSH 27 轮，Fox Runtime 30 轮</strong></summary>

在跨期 SQL 对账、乱序邮件回放、最优升级排程和跨时钟事故复盘中，六端均在首次交付时通过 **128/128** 项验收。前三题的程序还各通过了 64 个追加样本。

| 智能体 | 主对话轮数 | 全部请求 | 累计耗时 | 总 token |
| --- | ---: | ---: | ---: | ---: |
| Pi | 23 | 23 | 7 分 02 秒 | 371,181 |
| DSH | 27 | 31 | 11 分 02 秒 | 749,962 |
| **Fox Runtime** | **30** | **30** | **8 分 41 秒** | **708,193** |
| HanaAgent | 42 | 42 | 10 分 58 秒 | 1,159,804 |
| Claude Code | 53 | 53 | 12 分 11 秒 | 1,726,088 |
| Codex | 56 | 56 | 16 分 37 秒 | 1,129,908 |

</details>

2026-12-28 · Fox 通过 DriFox 无界面后端运行，使用内置工具和 Hook，未加载个人配置。各端保留自己的系统提示与工具。每个组合仅测一次，并发和网络会影响耗时。[逐题结果与测试方法](benchmarks/harness/LONG_RUNTIME.md) · [原始回执与交付文件](benchmarks/harness/long-deepseek-20261228.jsonl)

**[Fox Runtime 最新复测](benchmarks/harness/FOX_GUIDANCE.md)**　保留编辑必填参数，仅优化同一批工具调用的回传。用 Command Code 的 DeepSeek V4.1 Flash 对照回退版，五题最终通过 **156/160 → 158/160**，整题全对均为 4/5。模型请求 109 → 83 次，累计 54 分 14 秒 → 43 分 44 秒，总 token 6,616,341 → 3,831,741。收益主要在回归设计题。另测九项通用任务均为 9/9，累计耗时增加 14 秒。线路与上方六端测量不同，不能直接并表排名。

[上轮五版对照和回退依据](benchmarks/harness/FOX_DELIVERY.md)保留当时未提速的试验，以及三项文本编辑从 1/3 提升至 3/3 的独立测试。

## 从源码运行

准备 Git、[uv](https://docs.astral.sh/uv/) 和 Python 3.14 或更高版本。首次运行时，用仓库里的脚本下载匹配的 Servo 宿主。

```bash
git clone https://github.com/martin98-afk/DriFox.git
cd DriFox
uv sync --locked
uv run python tools/fetch_servo_host.py
uv run python main.py
```

<details>
<summary><strong>命令行、离屏自测与开发文档</strong></summary>

桌面界面位于 `plugins/qt_frontend/`，会话入口由 `plugins/session_service/` 发布。后端分层见[四层插件架构](docs/plugins/backend-layers.md)。参见[插件架构与 Qt 热重载](docs/plugins/drifox-zero.md)。

只运行对话和已启用的 IM 时，可用 `uv run --no-default-groups python cli.py serve`。Electron 主进程可以用标准输入输出接入，移动客户端可以通过受保护的本机 HTTP 接口接入。两者共用会话命令、状态和事件，详见[接入其它前端](docs/plugins/frontend.md)。

配置好模型后，可以从终端对当前目录提问。加上 `--jsonl` 会逐行输出工具调用和回复等事件。

```bash
uv run python cli.py chat -w . -z "项目的测试入口在哪里？" --jsonl
```

源码版支持在聊天框里运行 `/selftest`，无需选择模型。用 `/selftest report` 查看截图和日志。也可以直接运行下列命令。

```bash
uv run python -m tools.ui_selftest --case history
uv run python tools/verify_zero_reload.py --artifacts /tmp/drifox-reload
uv run pytest tests/ -x
uv run pytest tests/ui -m ui
```

[命令行指南](plugins/system-skills/skills/drifox-help/references/cli.md) · [应用架构](plugins/system-skills/skills/drifox-help/references/architecture.md) · [插件权限](docs/plugins/capabilities.md) · [贡献指南](CONTRIBUTING.md)

</details>

## 交流与反馈

在 [GitHub Issues](https://github.com/martin98-afk/DriFox/issues) 报告问题时，请附上系统、DriFox 版本和复现步骤，隐去密钥和私人对话。使用问题也可以加入 [QQ 技术支持群 697639901](https://qm.qq.com/q/qz6FzKuFBo)。

[![三只飘狐在星空下相聚，扫描二维码加入 DriFox 技术支持 QQ 群 697639901](images/readme/community.webp)](https://qm.qq.com/q/qz6FzKuFBo)

<p align="center">DriFox 飘狐 · <a href="LICENSE">GPL-3.0-or-later</a> · © Martin98-afk</p>
