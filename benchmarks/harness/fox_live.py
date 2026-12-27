"""隔离的 OpenCode 免费模型实测。仅 --live 连接指定网关。每题启动独立 DriFox 进程。"""

import argparse
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

from tools.eol_guard import write_text_keep_eol as write

MODEL = "iceman-contributor-free"
URL = "https://opencode.ai/zen/go/v1/chat/completions"
CASES = ("route", "merge", "boundary", "failover")
ROOT = Path(__file__).resolve().parents[2]


def fixture(case, seed):
    rng = random.Random(seed)
    nums = rng.sample(range(21, 89), 8)
    a, b, c, d, e, f, g, h = nums
    if case == "route":
        files = {
            "deploy.json": json.dumps({"region": "south", "config": "index.json"}),
            "index.json": json.dumps({"north": f"{b}.ini", "south": f"{a}.ini"}),
            f"{a}.ini": f"min={c}\nmax={d + c}\nreserve={e}\n",
            f"{b}.ini": f"min={f}\nmax={f + g}\nreserve={h}\n",
            "prod.ini": "# production\nsize=1\nbackup=1\n",
        }
        answer = str(2 * c + d - e)
        return (
            "从 deploy.json 获取 region 和 config 索引文件，再从索引中按 region 找到对应的 ini。"
            "只读取对应区域。将 prod.ini 的 size 改为该区域 min + max - reserve，只改这一项，最后只回复计算结果整数。",
            files,
            answer,
            {"prod.ini": files["prod.ini"].replace("size=1", "size=" + answer)},
            {f"{b}.ini"},
        )
    if case == "merge":
        files = {
            "a.csv": f"id,rev,qty\nx,1,{a}\ny,3,{b}\nz,2,{c}\n",
            "b.csv": f"id,rev,qty\ny,2,{d}\nz,4,{e}\nw,1,{f}\n",
            "adjust.json": json.dumps(dict(discard=["z"], delta={"x": -g, "w": h})),
        }
        total = a + b + f - g + h
        return (
            "合并 a.csv 与 b.csv，每个 id 只保留 rev 最大的行。按 adjust.json 先丢弃 discard，再给剩余 id 的 qty 加上 delta，"
            "缺失 delta 为 0。按 id 升序写入 result.csv，列为 id,qty，LF 结尾，不要改输入，最后只回复剩余 qty 总和。",
            files,
            str(total),
            {"result.csv": f"id,qty\nw,{f + h}\nx,{a - g}\ny,{b}\n"},
            set(),
        )
    if case == "boundary":
        files = {
            "rules.json": json.dumps({"active": "Retail", "threshold": c, "inclusive": True, "fallback": b}),
            "quota.py": f"class Legacy:\n    def quota(self, n):\n        return {a} if n > {d} else {e}\n\n"
            f"class Retail:\n    def quota(self, n):\n        return {f} if n > {d} else {e}\n",
            "probe.json": json.dumps([c - 1, c, c + 1]),
        }
        return (
            "按 rules.json 修复 quota.py 中 active 指定的类。达到阈值时返回该类原有的高档值，否则返回 fallback。"
            "保持原有格式，其他类和空行不变。计算修好后 probe.json 中三个输入对应的返回值之和。只回复总和整数。",
            files,
            str(b + 2 * f),
            {
                "quota.py": files["quota.py"].replace(
                    f"return {f} if n > {d} else {e}", f"return {f} if n >= {c} else {b}"
                )
            },
            set(),
        )
    files = {
        "primary.ini": f"workers={a}\nreserved={b}\nstatus=ok\n",
        "backup.ini": f"workers={c}\nreserved={d}\nstatus=ok\n",
        "plan.json": json.dumps({"promote": "backup", "shift": g, "spare": h}),
    }
    return (
        "按 plan.json 把 shift 个 workers 从 primary.ini 转给 backup.ini，若 primary 不足则只转移到剩 0。"
        "两个文件的 reserved 均保持不变。将 promote 指定的一方 status 改为 active，另一方改为 standby，保留行序和换行。"
        "最后只回复新 active 的 workers 减 spare 的整数。",
        files,
        str(c + min(g, a) - h),
        {
            "primary.ini": f"workers={a - min(g, a)}\nreserved={b}\nstatus=standby\n",
            "backup.ini": f"workers={c + min(g, a)}\nreserved={d}\nstatus=active\n",
        },
        set(),
    )


def clean_request(body, task) -> dict:
    """线上只发送自有合成任务和工具消息。丢弃所有宿主系统提示、记忆、身份、私有工具和元数据。"""
    messages = [
        {
            "role": "system",
            "content": "Work on a synthetic fixture. Use only relative paths and these tools. Read independent files together when possible. No explanations in final answer.",
        },
        {"role": "user", "content": task},
    ]
    known = set()
    for msg in body["messages"]:
        if msg["role"] == "assistant" and msg.get("tool_calls"):
            calls = [{k: c[k] for k in ("id", "function", "type")} for c in msg["tool_calls"]]
            known.update(c["id"] for c in calls)
            messages.append(dict(role="assistant", content="", tool_calls=calls))
        if msg["role"] == "tool" and msg.get("tool_call_id") in known:
            messages.append({k: msg[k] for k in ("role", "tool_call_id", "content")})
    tools = []
    for name, args in {
        "read": ["path"],
        "edit": ["path", "oldString", "newString"],
        "write": ["path", "content"],
    }.items():
        fields = {k: dict(type="string") for k in args}
        if name != "read":
            fields["description"] = {"type": "string"}
            args.append("description")
        tools.append(
            dict(
                type="function",
                function=dict(
                    name=name,
                    description={
                        "read": "Read one fixture file",
                        "edit": "Replace one unique literal",
                        "write": "Write complete file with LF endings",
                    }[name],
                    parameters=dict(type="object", required=args, properties=fields),
                ),
            )
        )
    return dict(
        model=MODEL,
        tools=tools,
        messages=messages,
        stream=True,
        stream_options={"include_usage": True},
        temperature=0,
        max_tokens=2048,
    )


@contextmanager
def upstream(state, wire, row):
    """显式记录短期限流。只按服务端给出的等待时间重试，计时包含全部尝试。"""
    for attempt in range(3):
        with state.client.stream(
            "POST",
            URL,
            json=json.loads(wire),
            headers={"Authorization": "Bearer " + state.key, "x-opencode-session": state.sid},
        ) as response:
            retry = response.headers.get("retry-after", "")
            if response.status_code != 429 or attempt == 2 or not retry.isdecimal() or not 1 <= int(retry) <= 30:
                yield response
                return
            row.setdefault("http_429_wait_s", []).append(int(retry))
        time.sleep(int(retry))


class RelayServer(ThreadingHTTPServer):
    state: SimpleNamespace


class Relay(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        state = cast(RelayServer, self.server).state
        started = False
        try:
            if state.failure or len(state.rows) >= 8:
                raise ValueError("request_limit")
            payload = clean_request(json.loads(self.rfile.read(int(self.headers["Content-Length"]))), state.prompt)
            wire = json.dumps(payload, ensure_ascii=False).replace(str(state.base), "/sandbox")
            if any(s in wire for s in ("/Users/", str(Path.home()), state.key, "BEGIN PRIVATE KEY", "enc:")):
                raise ValueError("isolation")
            import hashlib

            row: dict = {"request": len(state.rows) + 1}
            if not state.rows:
                # 文件引用与工具 ID 随会话生成，记录配对所需的原始题目摘要。
                row["task_digest"] = hashlib.sha256(state.prompt.encode()).hexdigest()
            state.rows.append(row)
            start = time.monotonic()
            with upstream(state, wire, row) as res:
                row["http"] = res.status_code
                if res.status_code != 200:
                    row["retry_after"] = res.headers.get("retry-after")
                    try:
                        error = json.loads(res.read()).get("error") or {}
                        row["category"] = str(error.get("type", ""))[:50]
                    except ValueError, AttributeError:
                        pass
                    raise ValueError("http_" + str(res.status_code))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                started = True
                for line in res.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data != "[DONE]":
                        chunk = json.loads(data)
                        model = chunk.get("model")
                        if model:
                            if model != MODEL:
                                raise ValueError("different_model")
                            row["model"] = model
                        if u := chunk.get("usage"):
                            row.update(
                                input=u.get("prompt_tokens"),
                                output=u.get("completion_tokens"),
                                cached=(u.get("prompt_tokens_details") or {}).get("cached_tokens"),
                            )
                        if chunk.get("choices"):
                            row.setdefault("first_event_s", round(time.monotonic() - start, 4))
                    else:
                        row["seconds"] = round(time.monotonic() - start, 4)
                    self.wfile.write(("data: " + data + "\n\n").encode())
                    self.wfile.flush()
        except Exception as exc:
            if not state.failure:
                state.failure = str(exc) if type(exc) is ValueError else type(exc).__name__
            if not started:
                self.send_error(400)


def child(case, seed, driver, url, base):
    prompt, files, answer, expected, forbidden = fixture(case, seed)
    work = base / "work"
    os.chdir(work)
    for name, value in files.items():
        write(work / name, value)
    from loguru import logger
    from PyQt5.QtWidgets import QApplication
    from plugins.cli.entry import _init_headless_backend
    from plugins.cli.cli_oneshot import run_oneshot
    from plugins.foundation.infra import dispatch
    from plugins.foundation.utils.config import Settings
    from plugins.tool_runtime.execution.tool_executor import ToolExecutor
    from plugins.tool_runtime.toolkit.result import ToolResult
    from fox_runtime import AgentEngine
    from fox_runtime.governance import RunJournal

    logger.remove()
    app = QApplication([])
    backend = _init_headless_backend(
        str(work), model_override="local-test", api_base_override=url, api_key_override="local-only"
    )
    assert backend is not None
    Settings.get_instance().llm_agent_runtime.value = driver
    calls = []
    failed_tools = []
    runs = []
    execute = ToolExecutor.execute
    native = AgentEngine.run

    async def verify(engine, session, **kwargs):
        runs.append(session.session_id)
        return await native(engine, session, **kwargs)

    def restricted(executor, name, args, *pos, **kw):
        path = args.get("path", "")
        ok = (
            isinstance(path, str)
            and path not in forbidden
            and "/" not in path
            and "\\" not in path
            and (
                (name == "read" and path in set(files) | set(expected))
                or (name in ("write", "edit") and path in expected)
            )
            and set(args) <= {"path", "oldString", "newString", "description", "content"}
            and all(isinstance(v, str) for v in args.values())
        )
        if not ok:
            calls.append("denied")
            return ToolResult(False, error="Only fixture files and declared tools are available.")
        calls.append(name)
        result = execute(executor, name, args, *pos, **kw)
        if not result.success:
            failed_tools.append(name)
        return result

    args = SimpleNamespace(
        oneshot=prompt,
        output_schema=None,
        output=io.StringIO(),
        resume=None,
        fork=None,
        json=False,
        jsonl=True,
        workdir=str(work),
    )
    with patch.object(AgentEngine, "run", verify), patch.object(ToolExecutor, "execute", restricted):
        start = time.monotonic()
        status = run_oneshot(backend, args)
        elapsed = time.monotonic() - start
        events = [json.loads(line) for line in args.output.getvalue().splitlines()]
        sid = events[0]["session_id"]
        assert dispatch.wait_for(lambda: not backend.session_removal_busy(sid), 10000)
        app.processEvents()
    assert runs == ([sid] if driver == "fox-runtime" else [])
    files_ok = all(
        (work / k).is_file() and (work / k).read_bytes() == v.encode() for k, v in {**files, **expected}.items()
    )
    text_ok = events[-1].get("content", "").strip() == answer
    audit = {}
    if runs:
        journal = RunJournal(base / "data" / "plugin_data" / "fox-runtime" / "runs.sqlite3")
        record = journal.get(journal.previous(sid))
        journal.close()
        assert record and (status or record["status"] == "completed")
        audit = dict(
            ledgers=len(record["ledgers"]),
            leases=sum(e["kind"] == "lease_consumed" for e in record["events"]),
            edges=len(record["evidence"]["edges"]),
            events=len(record["events"]),
        )
        assert audit["leases"] == len(calls)
        assert not any(e["kind"] == "lease_denied" for e in record["events"])
    return dict(
        elapsed_s=round(elapsed, 4),
        status=status,
        files_ok=files_ok,
        reply_ok=text_ok,
        calls=calls,
        failed_tools=failed_tools,
        numeric_reply=text if (text := events[-1].get("content", "").strip()).isdecimal() and len(text) <= 6 else None,
        expected=answer,
        reply_chars=len(events[-1].get("content", "")),
        wrong_files=[
            n for n, v in expected.items() if not (work / n).exists() or (work / n).read_bytes() != v.encode()
        ],
        passed=status == 0 and files_ok and text_ok and "denied" not in calls,
        audit=audit,
    )


def run_once(case, seed, driver, key):
    import httpx

    with tempfile.TemporaryDirectory() as tmp, httpx.Client(timeout=75, trust_env=False) as client:
        base = Path(tmp).resolve()
        for folder in ("home", "data", "work"):
            (base / folder).mkdir()
        env = dict(
            HOME=str(base / "home"),
            USERPROFILE=str(base / "home"),
            USER="tester",
            LOGNAME="tester",
            USERNAME="tester",
            PYTHONPATH=os.pathsep.join(str(ROOT / p) for p in ("fox-runtime/src", "drifox-zero")),
            PATH=os.environ["PATH"],
            DRIFOX_DATA_DIR=str(base / "data"),
            QT_QPA_PLATFORM="offscreen",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            DRIFOX_NO_CODEBUDDY_REFRESH="1",
            DRIFOX_SERVO_SWEEP="0",
            NO_PROXY="*",
        )
        state = SimpleNamespace(
            rows=[], failure="", key=key, client=client, base=base, sid=uuid.uuid4().hex, prompt=fixture(case, seed)[0]
        )
        with RelayServer(("127.0.0.1", 0), Relay) as server:
            server.state = state
            thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
            thread.start()
            url = f"http://127.0.0.1:{server.server_port}/v1"
            try:
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "benchmarks.harness.fox_live",
                        "--child",
                        case,
                        str(seed),
                        driver,
                        url,
                        str(base),
                    ],
                    cwd=ROOT,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=240,
                )
                if proc.returncode:
                    print(proc.stderr[-800:], file=sys.stderr)
                    result = dict(passed=False, error="worker")
                else:
                    result = json.loads(proc.stdout)
            except subprocess.TimeoutExpired:
                result = dict(passed=False, error="timeout")
            finally:
                server.shutdown()
                thread.join()
        metered = bool(state.rows) and all(
            t.get("model") == MODEL and t.get("input") and t.get("output") for t in state.rows
        )
        if state.failure or not metered:
            result["passed"] = False
        return dict(
            case=case,
            seed=seed,
            runtime=driver,
            model=MODEL,
            requests=state.rows,
            failure=state.failure,
            metered=metered,
            **result,
        )


def main():
    if sys.argv[1:2] == ["--child"]:
        _, _, case, seed, driver, url, base = sys.argv
        with redirect_stdout(sys.stderr):
            row = child(case, int(seed), driver, url, Path(base))
        print(json.dumps(row))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cases", nargs="+", choices=CASES, default=CASES)
    parser.add_argument("--seeds", type=int, nargs="+", default=[29])
    args = parser.parse_args()
    key = os.environ.pop("OPENCODE_API_KEY", "")
    if not key or key.startswith("enc:"):
        parser.error("需要已配置的 OPENCODE_API_KEY")
    drivers = ("builtin", "fox-runtime")
    rows = []
    for i, seed in enumerate(args.seeds):
        for j, case in enumerate(args.cases):
            for driver in drivers if (i + j) % 2 == 0 else drivers[::-1]:
                row = run_once(case, seed, driver, key)
                print(json.dumps(row), flush=True)
                rows.append(row)
                write(args.out, "".join(json.dumps(r) + "\n" for r in rows))
                if row["failure"] or not row["metered"] or row.get("error"):
                    raise SystemExit(1)


if __name__ == "__main__":
    main()
