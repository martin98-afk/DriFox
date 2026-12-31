"""在没有 qt_frontend 的临时分发目录中验证真实 CLI、IM 和两种 JS 接入方式。

可用 --python 指向 uv sync --no-default-groups 得到的纯后端解释器。
即使开发解释器已经安装了桌面依赖，测试也会拦截并记录每次尝试导入。
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path

from tools.eol_guard import write_text_keep_eol as write
from tools.fake_llm import _MODEL, _Handler, _build_text, _split_chunks


def _prepare(root, *, desktop_source=False):
    project = Path(__file__).resolve().parents[1]
    ignore = shutil.ignore_patterns(*(() if desktop_source else ("qt_frontend",)), "__pycache__", "*.pyc", ".git", "node_modules", ".pytest_cache")
    shutil.copytree(project / "plugins", root / "plugins", ignore=ignore)
    shutil.copytree(project / "drifox-zero/drifox_zero", root / "drifox_zero", ignore=ignore)
    shutil.copytree(project / "drifox_coding", root / "drifox_coding", ignore=ignore)
    shutil.copy2(project / "cli.py", root / "cli.py")
    (root / "home").mkdir()
    (root / "tests/fixtures").mkdir(parents=True)
    shutil.copy2(project / "tests/fixtures/frontend_client.mjs", root / "tests/fixtures")
    plugin = root / "data/plugins/zero-loopback"
    (plugin / ".drifox-plugin").mkdir(parents=True)
    (plugin / "services").mkdir()
    manifest = dict(
        name="zero-loopback",
        version="1.0.0",
        api_version=2,
        components=dict(services=True),
        capabilities=["service.system-im:register_platform", "service.system-im:sessions"],
    )
    write(plugin / ".drifox-plugin/plugin.json", json.dumps(manifest))
    shutil.copy2(project / "tests/ui/fixtures/zero_loopback.py", plugin / "services/__init__.py")
    write(
        root / "sitecustomize.py",
        """import sys, traceback
from pathlib import Path
class NoQt:
    def find_spec(self, name, *rest):
        if name.startswith(("PyQt", "PySide", "sip", "qframelesswindow", "plugins.qt_frontend")):
            with Path(__file__).with_name("qt-import.log").open("a") as out:
                print(name, file=out)
                traceback.print_stack(file=out)
            raise ImportError("禁止导入桌面模块")
sys.meta_path.insert(0, NoQt())
Path(__file__).with_name("guard-active").touch()
""",
    )


@contextmanager
def _model(root, requests):
    from tools.verify_zero_mailbox import Mailbox, START, TASK
    from tools.verify_zero_subagent import Delegation, PROMPT

    from tools.verify_zero_context import ContextRun

    project = Path(__file__).resolve().parents[1]
    context = ContextRun(project, root)
    delegate = Delegation(project, root)
    mailbox = Mailbox(root)
    interactions = []
    plain = []
    probe = root / "probe.txt"
    write(probe, "read-only-frontend-check")

    class LocalModel(_Handler):
        chunks = 40
        interval = 0.035

        def tool_request(self, request):
            body = json.dumps(request.get("messages"), ensure_ascii=False)
            if "verify-context-history" in body or "只总结本段已有记录" in body:
                return context.tool_request(self, request["messages"])
            if START in body or TASK in body:
                return mailbox.tool_request(self, request["messages"])
            if PROMPT in body or "只输出列表和总结" in body:
                return delegate.tool_request(self, request["messages"])
            if "verify-text-only" in body:
                # 即使供应商无视已公布的工具列表，也不能让无交互客户端无限等待。
                if not plain:
                    assert "question" not in {t.get("function", {}).get("name") for t in request.get("tools", [])}
                    name, args = "question", {"questions": [{"question": "无法显示的交互"}]}
                elif len(plain) == 1:
                    name, args = "read", {"path": str(probe)}
                else:
                    plain.append("read-only-frontend-check" not in body)
                    return None
                plain.append(name)
                return {
                    "index": 0, "id": f"plain_{len(plain)}", "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
                }
            if "verify-frontend-interaction" not in body:
                return None
            if len(interactions) == 0:
                name, args = "question", {"questions": [{"question": "选择颜色", "options": [{"label": "蓝色"}]}]}
            elif len(interactions) in (1, 2):
                name, args = "read", {"path": str(probe)}
            else:
                interactions.append(("read-only-frontend-check" in body, "蓝色" in body))
                return None
            interactions.append(name)
            return {
                "index": 0, "id": f"probe_{len(interactions)}", "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
            }

        def do_POST(self):
            requests.append(self.path)
            return super().do_POST()

    with ThreadingHTTPServer(("127.0.0.1", 0), LocalModel) as server:
        config = {
            "General": {"UseSystemKeyring": False, "SecretMode": "none", "AutoCheckUpdate": False},
            "Tools": {"Toggles": {"read": False}, "PermissionPolicy": {"read": "ask"}},
            "LLM": {
                "SelectedModel": "fake",
                "SavedProviders": {
                    "fake": {
                        "provider": "openai",
                        "provider_name": "openai",
                        "模型名称": _MODEL,
                        "API_URL": f"http://127.0.0.1:{server.server_port}/v1",
                        "API_KEY": "smoke-local",
                        "认证方式": "bearer",
                    }
                },
            },
        }
        context.configure(config, window=550000, percent=62)
        write(root / "data/app.config", json.dumps(config))
        chunks = LocalModel.chunks
        write(root / "expected.txt", "".join(_split_chunks(_build_text(chunks), chunks)))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield delegate, mailbox
        finally:
            server.shutdown()
            thread.join(3)
    assert mailbox.steps[-1] == "done" and mailbox.steps.count("answer") == 1
    assert mailbox.steps.count("child_resumed") == 1
    assert delegate.steps[0] == "subagent" and delegate.steps.count("list") == 1
    assert delegate.steps[-1] == "received"
    assert plain == ["question", "read", True], plain
    assert interactions == ["question", "read", "read", (True, True)], interactions


def verify(python=sys.executable, *, desktop_source=False):
    requests = []
    node = shutil.which("node")
    if not node:
        raise RuntimeError("此验收需要 Node.js 运行独立 JS 客户端")
    python = os.path.abspath(python)
    with tempfile.TemporaryDirectory(prefix="drifox-headless-") as directory:
        root = Path(directory).resolve()
        _prepare(root, desktop_source=desktop_source)
        env = {
            **{k: v for k, v in os.environ.items() if k.upper() in {
                "PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL", "LC_CTYPE",
                "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH", "TMP", "TEMP", "TMPDIR",
            }},
            "HOME": str(root / "home"), "USERPROFILE": str(root / "home"),
            "DRIFOX_DATA_DIR": str(root / "data"),
            "DRIFOX_NO_CODEBUDDY_REFRESH": "1", "DRIFOX_SERVO_SWEEP": "0",
            "NO_PROXY": "localhost,127.0.0.1,::1", "QT_QPA_PLATFORM": "offscreen",
            "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
            "PYTHONPATH": str(root), "PYTHON": python, "PYTHONUTF8": "1",
            "DRIFOX_FRONTEND_TOKEN": secrets.token_hex(32),
        }
        result = {}

        def client(target, *args):
            run = subprocess.run(
                [node, "tests/fixtures/frontend_client.mjs", target, *args], cwd=root,
                env=env, stdout=subprocess.PIPE, stderr=log, timeout=60,
            )
            assert run.returncode == 0, (root / "runtime.log").read_text(errors="replace")[-2600:]
            result.update(json.loads(run.stdout))

        with _model(root, requests) as (delegate, mailbox), (root / "runtime.log").open("wb") as log:
            server = subprocess.Popen(
                [python, "cli.py", "serve", "--port", "0"], cwd=root, env=env,
                stdout=subprocess.PIPE, stderr=log,
            )
            with ThreadPoolExecutor(max_workers=1) as pool:
                try:
                    line = pool.submit(server.stdout.readline).result(timeout=24)
                    assert line, (root / "runtime.log").read_text(errors="replace")[-2600:]
                    ready = json.loads(line)
                    assert ready["type"] == "ready" and ready["transport"] == "http"
                    client(ready["url"], "detach")
                    assert server.poll() is None
                    client(ready["url"], "resume")
                    client(ready["url"])
                finally:
                    server.terminate()
                    try:
                        server.wait(10)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait(5)
            if os.name != "nt":
                assert server.returncode == 0, server.returncode
            (root / "data/inbox").unlink()
            client("stdio")
            cli = subprocess.run(
                [python, "cli.py", "chat", "--jsonl", "-z", "验证命令行"], cwd=root, env=env,
                stdout=subprocess.PIPE, stderr=log, timeout=30,
            )
            assert cli.returncode == 0, (root / "runtime.log").read_text(errors="replace")[-1800:]
            assert (root / "expected.txt").read_text(encoding="utf-8") in json.loads(cli.stdout.splitlines()[-1]).values()
        assert (root / "guard-active").exists()
        if (root / "qt-import.log").exists():
            raise AssertionError((root / "qt-import.log").read_text()[-1900:])
        runtime_log = (root / "runtime.log").read_text(errors="replace")
        assert "Traceback" not in runtime_log and "Failed to cleanup" not in runtime_log, runtime_log[-2400:]
        # 独立前端的四次压缩验收请求分别准备历史、调用工具、生成摘要和继续回答。
        assert requests == ["/v1/chat/completions"] * (12 + 4 + 1 + delegate.requests + mailbox.requests), requests
        return dict(result, model_calls=len(requests), qt_imports=0, cli=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--desktop-source", action="store_true", help="保留桌面插件源码，仍禁止导入桌面模块")
    print(json.dumps(verify(**vars(parser.parse_args())), indent=2))
