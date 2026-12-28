"""三套本机原生入口。只有本机临时代理凭据进入子进程。"""

import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from tools.eol_guard import write_text_keep_eol as write

ROOT = Path(__file__).resolve().parents[2]
MODEL = "deepseek-v4.1-flash"
EFFORT = "medium"


def _fox_child():
    from fox_runtime import AgentEngine
    from loguru import logger
    from PyQt5.QtWidgets import QApplication

    from plugins.cli.cli_oneshot import run_oneshot
    from plugins.cli.entry import _init_headless_backend
    from plugins.foundation.infra import dispatch
    from plugins.foundation.utils.config import Settings

    logger.remove()
    app = QApplication([])
    request = json.load(sys.stdin)
    work = request["work"]
    os.chdir(work)
    backend = _init_headless_backend(
        work, model_override=MODEL, api_base_override=request["url"], api_key_override=request["gate"]
    )
    if not backend:
        raise RuntimeError("Fox 启动失败")
    Settings.get_instance().llm_agent_runtime.value = "fox-runtime"
    original = AgentEngine.run
    runs = []

    async def watch(engine, session, **kwargs):
        result = await original(engine, session, **kwargs)
        runs.append([session.session_id, result.status.value, result.steps])
        return result

    args = SimpleNamespace(
        oneshot=request["prompt"],
        output_schema=None,
        output=io.StringIO(),
        resume=request.get("resume"),
        fork=None,
        json=False,
        jsonl=True,
        workdir=work,
    )
    with patch.object(AgentEngine, "run", watch):
        start = time.monotonic()
        rc = run_oneshot(backend, args)
        end = time.monotonic()
        dispatch.wait_for(lambda: bool(runs), 3000)
    events = [json.loads(line) for line in args.output.getvalue().splitlines()]
    if len(runs) != 1 or runs[0][0] != events[0]["session_id"]:
        raise RuntimeError("Fox 实际入口不符")
    print(
        json.dumps(
            dict(
                start=start,
                end=end,
                done=rc == 0 and runs[0][1] == "completed",
                steps=runs[0][2],
                **({"session": runs[0][0]} if "resume" in request else {}),
                **(
                    {"answer": next((x.get("content") for x in events if x["type"] == "turn.completed"), None)}
                    if request.get("capture_reply")
                    else {}
                ),
                status=runs[0][1],
                tools=[(e["name"], e["success"]) for e in events if e["type"] == "tool.finished"],
            )
        ),
        flush=True,
    )
    app.processEvents()


def home_env(root):
    home = root / "home"
    home.mkdir(exist_ok=True)
    temp = root / "tmp"
    temp.mkdir(exist_ok=True)
    return dict(
        HOME=str(home),
        USERPROFILE=str(home),
        USER="tester",
        LOGNAME="tester",
        USERNAME="tester",
        PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        LANG="en_US.UTF-8",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        TMPDIR=str(temp),
        NO_PROXY="*",
        QT_QPA_PLATFORM="offscreen",
        PYTHONDONTWRITEBYTECODE="1",
    )


@contextmanager
def process(cmd, env, cwd, **options):
    with subprocess.Popen(cmd, cwd=cwd, env=env, start_new_session=True, **options) as proc:
        try:
            yield proc
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)


def restricted(root, command):
    # 限制外连和落盘，允许本机回环、试验目录与系统临时目录。
    if sys.platform != "darwin":
        raise RuntimeError("本机隔离配置只用于 macOS")
    profile = f"""(version 1)
    (allow default)
    (deny network-outbound)
    (allow network-outbound (remote ip "localhost:*") (remote unix-socket))
    (deny file-write*)
    (allow file-write* (subpath {json.dumps(str(root))}) (literal "/dev/null") (literal "/dev/urandom")
      (subpath "/dev/fd") (subpath "/private/var/folders") (subpath "/dev/tty"))
    (deny file-read* (subpath {json.dumps(str(ROOT / ".drifox"))}) (subpath {json.dumps(str(Path.home() / ".codex"))})
      (subpath {json.dumps(str(ROOT / "tests"))}) (subpath {json.dumps(str(ROOT / ".git"))})
      (regex #"/benchmarks/harness/(challenge|mode_box|__pycache__/challenge)")
      (regex #"/benchmarks/harness/(__pycache__/)?(general_scenarios|general_hard|fox_scenarios|fox-scenarios|GENERAL_SCENARIOS|frontier|FRONTIER)"))
    """
    return ["/usr/bin/sandbox-exec", "-p", profile, *command]


def fox(root, work, url, gate, prompt, timeout, *, chain=None, capture_reply=False):
    env = home_env(root)
    source = Path(os.environ.get("CROSS_FOX_ROOT", ROOT))
    env.update(
        DRIFOX_DATA_DIR=str(root / "data"),
        DRIFOX_NO_CODEBUDDY_REFRESH="1",
        DRIFOX_SERVO_SWEEP="0",
        PYTHONPATH=os.pathsep.join(str(source / sub) for sub in ("fox-runtime/src", "drifox-zero")),
    )
    cmd = restricted(root, [sys.executable, "-m", "benchmarks.harness.cross_clients"])
    request: dict = dict(work=str(work), url=url, gate=gate, prompt=prompt)
    if capture_reply:
        request["capture_reply"] = True
    if chain is not None:
        request["resume"] = chain.get("session")
    payload = json.dumps(request)
    with process(
        cmd, env, source, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    ) as proc:
        out, err = proc.communicate(payload, timeout=timeout)
        if proc.returncode:
            print("Fox exit", proc.returncode, flush=True)
            return dict(done=False, status="child_error", end=time.monotonic(), tools=[])
        result = json.loads(out.strip().splitlines()[-1])
        if chain is not None:
            session = result.pop("session")
            if not session or chain.setdefault("session", session) != session:
                raise RuntimeError("未恢复原会话")
        return result


def codex(root, work, url, gate, prompt, timeout):
    exe = os.getenv("CROSS_CODEX") or shutil.which("codex")
    if not exe:
        raise RuntimeError("未找到 codex")
    env = home_env(root)
    conf = root / "codex"
    conf.mkdir()
    env.update(CODEX_HOME=str(conf), LOCAL_RELAY=gate, no_proxy="127.0.0.1,localhost")
    write(
        conf / "config.toml",
        f'''model_provider = "bench"
model = "{MODEL}"
model_reasoning_effort = "{EFFORT}"
[model_providers.bench]
name = "bench"
base_url = "{url.replace("127.0.0.1", "localhost")}"
request_max_retries = 0
stream_max_retries = 0
stream_idle_timeout_ms = {max(300000, timeout * 1000)}
env_key = "LOCAL_RELAY"
wire_api = "responses"
''',
    )
    cmd = [
        exe,
        "exec",
        "--disable",
        "system_proxy_fallback",
        "--ephemeral",
        "--skip-git-repo-check",
        "--no-read-memories",
        "--no-subagents",
        "--web-search",
        "disabled",
        "--sandbox",
        "workspace-write",
        "--json",
        "-",
    ]
    start = time.monotonic()
    with process(
        cmd, env, work, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    ) as proc:
        out, err = proc.communicate(prompt, timeout=timeout)
        end = time.monotonic()
        events = [json.loads(v) for v in out.splitlines() if v.startswith("{")]
        if not events:
            raise RuntimeError("codex child " + str(proc.returncode))
        tools = [
            (i["type"], i.get("exit_code", 0) == 0 and i.get("status") != "failed")
            for v in events
            if v["type"] == "item.completed" and (i := v["item"])["type"] not in ("agent_message", "reasoning", "error")
        ]
        return dict(
            start=start,
            end=end,
            done=proc.returncode == 0 and events[-1]["type"] == "turn.completed",
            status=events[-1]["type"],
            tools=tools,
            cli_usage=events[-1].get("usage"),
        )


def hana_path():
    if custom := os.environ.get("HANA_SERVER_BIN"):
        return Path(custom).resolve(strict=True)
    candidates = list((Path.home() / ".hanako/artifacts/server").glob("*/hana-server"))
    if len(candidates) != 1:
        raise RuntimeError("请通过 HANA_SERVER_BIN 指定本机 hana-server")
    return candidates[0]


def hana(root, work, url, gate, prompt, timeout):
    from importlib import import_module

    connect = import_module("websockets.sync.client").connect

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    home = root / "home/.hanako"
    env = home_env(root)
    env.update(HANA_HOME=str(home), HANA_WORKSPACE_ROOT=str(work.parent), HANA_PORT=str(port))
    # Hana 自行给 exec_command 应用 Seatbelt，macOS 禁止嵌套沙箱。
    cmd = [str(hana_path())]
    with process(cmd, env, work, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
        info = home / "server-info.json"
        until = time.monotonic() + 30
        while not info.exists():
            if proc.poll() is not None or time.monotonic() > until:
                raise RuntimeError(f"Hana 未就绪 {proc.poll()}")
            time.sleep(0.05)
        data = json.loads(info.read_bytes())
        if data["pid"] != proc.pid or data["port"] != port or data["host"] != "127.0.0.1":
            raise RuntimeError("Hana 进程身份不符")
        headers = {"Authorization": "Bearer " + data["token"]}
        addr = f"127.0.0.1:{port}"
        with httpx.Client(base_url="http://" + addr, headers=headers, trust_env=False, timeout=30) as client:
            provider = dict(
                api_key=gate,
                api="openai-completions",
                base_url=url,
                models=[
                    dict(id=MODEL, name=MODEL, contextWindow=200000, maxTokens=32768, reasoning=True, input=["text"])
                ],
            )
            client.put("/api/config", json=dict(providers=dict(bench=provider))).raise_for_status()
            cfg = dict(
                modelId=MODEL,
                provider="bench",
                memoryEnabled=False,
                thinkingLevel=EFFORT,
                namespace="code",
                cwd=str(work),
            )
            ses = client.post("/api/sessions/new", json=cfg).raise_for_status().json()
        if (ses["cwd"], ses["modelProvider"], ses["modelId"]) != (str(work), "bench", MODEL):
            raise RuntimeError("Hana 会话设置不符")
        event = dict(
            type="prompt",
            text=prompt,
            clientMessageId="client-user-" + str(uuid.uuid4()),
            sessionPath=ses["path"],
            sessionId=ses["sessionId"],
        )
        with connect(f"ws://{addr}/ws", additional_headers=headers, proxy=None, max_size=16_000_000) as ws:
            start = time.monotonic()
            ws.send(json.dumps(event, ensure_ascii=False))
            active = False
            tools = []
            inflight = {}
            while True:
                msg = json.loads(ws.recv(timeout=max(0.1, timeout - (time.monotonic() - start))))
                typ = msg.get("type", "")
                if msg.get("sessionPath") not in (None, ses["path"]) or msg.get("sessionId") not in (
                    None,
                    ses["sessionId"],
                ):
                    continue
                if typ == "status" and msg.get("isStreaming"):
                    active = True
                if typ == "tool_start":
                    inflight[msg.get("id")] = len(tools)
                    tools.append([msg.get("name"), None])
                if typ == "tool_end" and msg.get("id") in inflight:
                    tools[inflight.pop(msg.get("id"))][1] = msg.get("success", True)
                if typ in ("error", "permission_request", "approval_request") or (
                    typ == "status" and msg.get("isStreaming") is False and active
                ):
                    return dict(
                        start=start,
                        end=time.monotonic(),
                        done=typ == "status",
                        version=data["version"],
                        status=typ,
                        tools=tools,
                    )


if __name__ == "__main__":
    _fox_child()
