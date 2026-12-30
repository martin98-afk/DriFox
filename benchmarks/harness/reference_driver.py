"""仅供隔离的 A/B 回放。应用目录和正式运行时注册表均不安装此插件。"""


class ReferenceLoop:
    id = "benchmark-reference"
    label = "测试基准"

    @staticmethod
    def run(turn) -> None:
        while not turn.cancelled:
            step = turn.infer()
            if step is None:
                return
            if step.kind == "tools":
                if not turn.execute_tools():
                    return
            elif step.kind == "answer" and not turn.finish():
                return


def register(registry):
    registry.register(ReferenceLoop())


def install_reference(data):
    from pathlib import Path

    from tools.eol_guard import write_text_keep_eol

    root = data / "plugins" / ReferenceLoop.id
    manifest = root / ".drifox-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    write_text_keep_eol(
        manifest,
        '{"name":"benchmark-reference","version":"0.0.1","api_version":2,"type":"user",'
        '"components":{"agent_runtimes":true},"capabilities":[]}',
    )
    module = root / "agent_runtimes" / "reference.py"
    module.parent.mkdir(exist_ok=True)
    write_text_keep_eol(module, Path(__file__).read_text(encoding="utf-8"))
