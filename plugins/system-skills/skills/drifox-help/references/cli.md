# 从命令行使用 DriFox

以下示例从已安装项目依赖的源码目录运行。查看本机支持的参数用 `python cli.py chat --help`，查看已配置的模型供应商用 `python cli.py providers`。

```sh
python cli.py chat -w "项目目录" -z "这个项目的测试入口在哪里？" --jsonl
```

将「项目目录」替换成实际路径。单次提问用 `-z`，从标准输入读问题用 `-z -`。省略 `-z` 可进入交互聊天。需要指定供应商和模型时，用 `-p` 和 `-m`。

`--jsonl` 逐行输出事件。取事件里的 `session_id`，下次运行 `chat -z "继续刚才的问题" --resume <ID>` 可沿用原会话；使用 `--fork <ID>` 会从相同历史开始并生成新会话 ID。两种参数均用于单次提问，选其中一个。

若任务涉及 Git 文件恢复，用 `python cli.py turns --help` 查看回合记录命令。终端中分叉聊天同样只复制会话历史。文件恢复的范围见[回合改动](harness.md)。
