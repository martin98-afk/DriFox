# 脚本运行和回合改动

在 DriFox 对话框输入问题即可使用助手。要查看或恢复文件，打开「工作树管理 → 工作目录 → 回合改动」。以下命令供需要从终端或脚本运行任务的用户使用。

Windows 版在 `Drifox.exe` 旁提供 `drifox-cli.exe`。在安装目录打开 PowerShell 后可以直接检验入口：

```powershell
.\drifox-cli.exe --help
```

如果终端已在要处理的项目目录，默认安装位置的用法如下。自定义安装时把第一行换成实际路径。需要续跑或分叉时，用前一次输出的 `session_id` 替换示例中的 ID。

```powershell
$cli = Join-Path $env:ProgramFiles 'Drifox\drifox-cli.exe'
& $cli chat -w . -z "概括本项目" --jsonl
& $cli chat -w . --resume YOUR_SESSION_ID -z "继续上一项" --jsonl
& $cli chat -w . --fork YOUR_SESSION_ID -z "考虑另一种方案" --jsonl
Get-Content -Raw prompt.txt | & $cli chat -z - --output-schema result-schema.json --jsonl
```

macOS 的入口是应用包内的 `Contents/MacOS/drifox-cli`，常规安装可运行 `"/Applications/Drifox.app/Contents/MacOS/drifox-cli" --help`。Linux 在发行包解压目录运行 `./drifox-cli --help`。这些入口接受相同的子命令。

`-z -` 从标准输入读取提示。每条 JSONL 事件带类型，回合启动后带会话 ID。事件包括 `turn.started`、`text.delta`、`tool.started`、`tool.finished` 和终态 `turn.completed` 或 `turn.failed`。`--json` 提供单份汇总。Schema 作为回复要求交给模型，CLI 在本地解析并校验最终回复。错误退出码为非零。需要人工审批的工具在非交互模式下被拒绝。

在桌面的工作树管理页点击「工作目录 → 回合改动」，勾选「记录此工作树的后续回合」。再次打开，可选回合、预览差异、多选文件并恢复。快照比较主对话工作线程开始和结束时 Git 可见的工作树内容；同一时段其他程序的修改也会出现在差异中。Git 忽略的未跟踪文件及子模块内部内容不纳入恢复。备份存放在该仓库本地的 Git 对象库，独立索引保留用户暂存区。

```powershell
& $cli turns -w . enable
& $cli turns -w . list
& $cli turns -w . show YOUR_TURN_ID
& $cli turns -w . restore YOUR_TURN_ID app/example.py
& $cli turns -w . disable
```

恢复按仓库根相对路径选择，所选文件出现后续改动时会报错。关闭记录后仍可查看已有快照。
