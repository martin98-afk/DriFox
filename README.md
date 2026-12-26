<p align="center">
  <img src="images/readme/drifox.webp" width="100%" alt="DriFox · 橙色的飘狐跃过群山，追向一颗星">
</p>

<h1 align="center">DriFox 飘狐 · 桌面 AI 工作台</h1>

<p align="center">
  连接自己的模型，让一个助手或一支智能体团队在项目里读代码、改文件、跑测试。<br>
  你可以跟进每项任务，在回复下方逐个审查改动。
</p>

<p align="center">
  <a href="https://github.com/martin98-afk/DriFox/releases"><strong>下载桌面版</strong></a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#团队协作">团队协作</a> ·
  <a href="#从源码运行">从源码运行</a> ·
  <a href="CHANGELOG.md">更新日志</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/readme/workspace-dark.webp">
  <img src="images/readme/workspace-light.webp" width="100%" alt="飘狐工作台，左侧按项目整理会话，右侧在回复下方展开本轮更改的三个文件和增删行数">
</picture>

<p align="center"><sub>本文界面取自 DriFox，使用虚构项目「星野相册」演示对话、任务进度和测试结果。</sub></p>

## 快速开始

在 [Releases](https://github.com/martin98-afk/DriFox/releases) 下载对应平台的文件。安装包已包含 Python 和 Servo 网页宿主。

| Windows · x86_64 | macOS · Apple Silicon | Linux · x86_64 |
| :--- | :--- | :--- |
| 运行 `.exe` 安装程序 | 打开 `.dmg`，将应用拖入「应用程序」 | 解压 `.tar.gz`，运行 `Drifox/Drifox` |

1. **接入模型。** 在首次引导或系统设置中点「添加供应商」，填入 API Key，或按页面提示登录。使用 OpenAI 兼容服务时，选「自定义供应商」，填写 API URL 并启用目标聊天模型。[模型配置与排错](plugins/system-skills/skills/drifox-help/references/models.md)
2. **打开项目。** 在项目菜单点「新建项目」，添加代码所在的文件夹。可以同时添加前端、服务端和文档目录，工具默认在主工作区运行。
3. **交给助手第一件事。** 在输入框下方选择模型，输入 `@` 引用项目文件或旧会话。第一次接手仓库时，可以这样问。

> 找到这个项目的启动入口和测试命令。列出你读过的文件，标明每条命令的出处。先不要改文件。

打开输入框下方的「工具权限」，可以把写文件、执行命令等操作设为「询问用户」或「直接拒绝」。

> [!IMPORTANT]
> 开启账户云同步会把供应商配置和 API Key 上传到你的私有仓库。选择「密码加密」时上传密文，选择「系统钥匙串」或「不加密」时上传明文。

## 团队协作

只想请另一个智能体复查一段代码，可以在当前对话里把任务交给[子代理](docs/plugins/subagents.md)。需要多个智能体分工、持续跟进时，在输入框发送 `/team --load=default-team`，加载[内置团队](plugins/system-team-templates/team_templates/default-team.yaml)。

> 给相册加一个「只看收藏」开关，切换相册时保留选择。请先梳理现有逻辑，再实现和补测试。安排独立审查，特别检查取消最后一张收藏时会发生什么。

一支团队在侧栏占一个入口。点「成员」切换对话，每位成员各自保留模型、工具权限和草稿。在成员页打开**团队任务板**，可以看到谁在做什么、哪些任务还在等待。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/readme/tasks-dark.webp">
  <img src="images/readme/tasks-light.webp" width="100%" alt="星野相册的团队任务板，规划和实现已经完成，测试与审查正在进行，负责人分别是 build 和 review">
</picture>

<details>
<summary><strong>展开消息泳道，看看谁提出了补测要求</strong></summary>

在「消息泳道」里，`review` 提醒 `build` 补测空状态，`build` 随后回报已补充用例。点开带任务编号的消息，还能回到关联任务。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/readme/timeline-dark.webp">
  <img src="images/readme/timeline-light.webp" width="100%" alt="团队消息泳道，按时间展示 leader 派单、plan 提供方案，以及 review 和 build 沟通补测的过程">
</picture>

[切换成员与恢复历史团队](plugins/system-skills/skills/drifox-help/references/teams.md) · [任务依赖、认领和交接](plugins/team-board/README.md)

</details>

## 试另一种方案，或恢复文件

**保留原来的讨论。** 在某条回答下方点「分支」，新会话会从这一轮继续。例如，在分支里讨论「每个相册分别记住筛选条件」，原对话仍可继续。聊天分支只复制对话历史，磁盘文件保持原样。[会话搜索、引用与交接](plugins/system-skills/skills/drifox-help/references/sessions.md)

**恢复某个文件。** 在 Git 项目中，先打开「工作目录 → 回合改动」，勾选「记录后续回合」。之后可以选中某一轮，预览差异，只把选中的文件恢复到该轮开始时的状态。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/readme/changes-dark.webp">
  <img src="images/readme/changes-light.webp" width="100%" alt="回合改动页，左侧选择 src/stores/album.ts，右侧预览收藏筛选的代码差异，底部可以恢复所选文件">
</picture>

快照也会记录同一时段其他程序对工作树的改动。若所选文件后来又被修改，恢复会中止。[查看快照范围与限制](plugins/system-skills/skills/drifox-help/references/harness.md)

## 让助手熟悉你的项目

| 想做的事 | 在哪里设置 |
| --- | --- |
| 让助手遵循仓库约定 | 把测试命令、目录边界和代码规范写进 `AGENTS.md`，在助手中心开启「项目笔记」。[项目指令与记忆](plugins/system-skills/skills/drifox-help/references/customization.md) |
| 复用团队的工作步骤 | 在 `.drifox/skills/<技能名>/SKILL.md` 保存流程，启用项目技能后用斜杠选取。[编写技能](plugins/system-skills/skills/skill-creator/SKILL.md) |
| 连接外部工具 | 在「能力管理 → MCP」配置服务。助手可按任务搜索工具、获取参数，执行时仍会检查权限。[工具发现与授权](plugins/system-skills/skills/drifox-help/references/mcp.md) |
| 扩展桌面或接入新服务 | 通过插件添加工具、设置页、侧栏入口或消息平台。[插件开发](plugins/system-skills/skills/plugin-creator/SKILL.md) · [界面扩展](docs/plugins/ui-slots.md) · [消息网关](docs/plugins/gateway-platforms.md) |

找不到某个入口时，在对话里输入 `/drifox-help`，或直接查阅[内置使用指南](plugins/system-skills/skills/drifox-help/SKILL.md)。

## 从源码运行

准备 Git、[uv](https://docs.astral.sh/uv/) 和 Python 3.14 或更高版本。首次运行需要下载与当前代码匹配的 Servo 宿主。

```bash
git clone https://github.com/martin98-afk/DriFox.git
cd DriFox
uv sync --locked
uv run python tools/fetch_servo_host.py
uv run python main.py
```

<details>
<summary><strong>命令行、离屏自测与开发文档</strong></summary>

配置好模型后，可以从终端对当前目录提问。加上 `--jsonl` 会逐行输出工具调用和回复等事件。

```bash
uv run python cli.py chat -w . -z "项目的测试入口在哪里？" --jsonl
```

源码版支持在聊天框里运行 `/selftest`，无需选择模型。用 `/selftest report` 查看截图和日志。也可以直接运行下列命令。

```bash
uv run python -m tools.ui_selftest --case history
uv run pytest tests/ -x
uv run pytest tests/ui -m ui
```

[命令行指南](plugins/system-skills/skills/drifox-help/references/cli.md) · [应用架构](plugins/system-skills/skills/drifox-help/references/architecture.md) · [插件权限](docs/plugins/capabilities.md) · [贡献指南](CONTRIBUTING.md)

</details>

## 交流与反馈

在 [GitHub Issues](https://github.com/martin98-afk/DriFox/issues) 报告问题时，请附上系统、DriFox 版本和复现步骤，隐去密钥和私人对话。使用问题也可以加入 [QQ 技术支持群 697639901](https://qm.qq.com/q/qz6FzKuFBo)。

[![三只飘狐在星空下相聚，扫描二维码加入 DriFox 技术支持 QQ 群 697639901](images/readme/community.webp)](https://qm.qq.com/q/qz6FzKuFBo)

<p align="center">DriFox 飘狐 · <a href="LICENSE">GPL-3.0-or-later</a></p>
