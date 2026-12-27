"""四种原生协作路径的同模型桌面基准。仅显式 --live 才连接 CodeBuddy HY 免费模型。"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

from benchmarks.harness.mode_tasks import CASES, MODES, evaluate
from tools.eol_guard import write_text_keep_eol as write
from tools.verify_zero_reload import verify

MODEL = "hy4flash-free"
URL = "https://copilot.tencent.com/v2/chat/completions"
HERE = Path(__file__).parent


def _store(path, data):
    write(path, json.dumps(data, ensure_ascii=False, indent=2))


def _summarize(raw):
    """记录用量和工具名称，不持久化模型请求、私有推理或鉴权头。"""
    tools = []
    usage = {}
    model = ""
    for line in raw.decode(errors="replace").splitlines():
        line = line.removeprefix("data:").strip()
        if not line.startswith("{"):
            continue
        chunk = json.loads(line)
        model = chunk.get("model") or model
        usage = chunk.get("usage") or usage
        for choice in chunk.get("choices", []):
            message = choice.get("delta") or choice.get("message") or {}
            for call in message.get("tool_calls", []):
                if name := call.get("function", {}).get("name"):
                    tools.append(name)
    return dict(
        model=model,
        tools=tools,
        prompt=usage.get("prompt_tokens"),
        completion=usage.get("completion_tokens"),
        cached=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
    )


def _handler(root, headers, gate, records, cap):
    lock = threading.Lock()

    class Proxy(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            if self.path != "/v1/chat/completions" or self.headers.get("Authorization") != "Bearer " + gate:
                self.send_error(403)
                return
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if body.get("model") != MODEL:
                self.send_error(400)
                return
            if body.get("stream"):
                body["stream_options"] = {**(body.get("stream_options") or {}), "include_usage": True}
            with lock:
                if len(records) >= cap:
                    write(root / "aborted", "request_limit")
                    self.send_error(429)
                    return
                rec: dict = dict(
                    start=time.monotonic(),
                    follow_up=(root / "follow-up").is_file(),
                    title=any(
                        s in str(body["messages"][0].get("content")) for s in ("对话标题助手", "根据对话生成标题")
                    ),
                )
                records.append(rec)
                i = len(records)
            marker = root / "requests" / f"{i}.pending"
            write(marker, "start")
            raw = bytearray()
            try:
                with (
                    httpx.Client(timeout=75, trust_env=False) as client,
                    client.stream("POST", URL, headers=headers, json=body) as reply,
                ):
                    rec["status"] = reply.status_code
                    self.send_response(reply.status_code)
                    self.send_header("Content-Type", reply.headers.get("Content-Type", "text/event-stream"))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if not reply.is_success:
                        write(root / "aborted", f"http_{reply.status_code}")
                        return
                    for part in reply.iter_bytes():
                        raw.extend(part)
                        self.wfile.write(part)
                        self.wfile.flush()
                    rec.update(_summarize(raw))
            except (httpx.HTTPError, OSError, ValueError) as exc:
                rec["error"] = type(exc).__name__
                with lock:
                    if not (root / "aborted").exists():
                        write(root / "aborted", "transport")
            finally:
                rec["end"] = time.monotonic()
                if marker.exists():
                    marker.rename(marker.with_suffix(".done"))
                self.close_connection = True
                print(i, rec.get("status"), rec.get("tools"), rec.get("prompt"), rec.get("completion"), flush=True)

    return Proxy


def _install_guard(root):
    hooks = root / "plugins/system-hooks/hooks"
    shutil.copy2(HERE / "mode_scope.py", hooks / "mode_scope.py")
    path = hooks / "hooks.json"
    cfg = json.loads(path.read_bytes())
    for name in ("PreToolUse", "PostToolUse"):
        cfg["hooks"].setdefault(name, []).insert(
            0,
            {
                "hooks": [
                    {
                        "id": "benchmark_" + name,
                        "type": "python",
                        "function": ".mode_scope:hook",
                        "add_output_to_context": False,
                    }
                ]
            },
        )
    _store(path, cfg)


def _worked(case, first, second):
    """核对执行回执。子代理共享父 session，只能区分子代理和主会话，不能推断子代理 ID。"""

    def times(events, tool, name):
        return [e["time"] for e in events if e["tool"] == tool and e["file"] == name]

    if case == "audit":
        return bool(times(first, "read", "mail.csv") and times(second, "read", "usage.csv"))
    if case == "review":
        return bool(times(first, "read", "shipping.py") and times(second, "read", "credits.py"))
    writes = times(first, "write", CASES[case].artifact)
    if not writes:
        return False
    if case == "orders":
        return any(t < max(writes) for t in times(first, "read", "orders.csv")) and all(
            any(t > max(writes) for t in times(second, "read", f)) for f in ("orders.csv", "totals.csv")
        )
    reads = times(first, "read", "schema.sql")
    other = times(second, "read", "schema.sql")
    return any(t < max(writes) for t in reads) and bool(other) and (first is not second or len(reads) >= 2)


def _mode_ok(mode, events, result, case):
    successful = [e for e in events if e["ok"]]
    parent = result["parent"]

    def by(session):
        return [e for e in successful if e["session"] == session and not e["sub"]]

    def children(tool):
        return {e["child"] for e in by(parent) if e["tool"] == tool and e.get("child")}

    sub = children("subagent")
    threads = children("create_thread")
    tasks = result["tasks"]
    members = result["members"]
    if mode == "single":
        return (
            not any((tasks, threads, sub, result["sub_finished"], members))
            and bool(successful)
            and len(by(parent)) == len(successful)
        )
    if mode == "subagents":
        work = [e for e in successful if e["sub"]]
        agents = {e.get("agent") for e in by(parent) if e["tool"] == "subagent" and e.get("child") in sub}
        return (
            not (threads or tasks or members)
            and len(sub) == 2
            and sub == set(result["sub_finished"])
            and agents == {"build", "review"}
            and result["sub_notices"] >= 2
            and not result.get("sub_errors")
            and _worked(case, work, work)
        )
    if mode == "threads":
        return (
            not (sub or tasks or members)
            and len(threads) == 2
            and threads <= children("read_thread")
            and any(e["tool"] == "wait_threads" for e in by(parent))
            and any(_worked(case, by(a), by(b)) for a in threads for b in threads if a != b)
        )
    return (
        mode == "team"
        and not (threads or sub)
        and members.get("leader") == parent
        and {"build", "review"} <= members.keys()
        and len({members["build"], members["review"], parent}) == 3
        and {"build", "review"} <= {t["owner"] for t in tasks}
        and all(t["status"] == "completed" for t in tasks)
        and _worked(case, by(members["build"]), by(members["review"]))
    )


def _usage(requests):
    return {
        k: sum(r[k] for r in requests) if requests and all(r.get(k) is not None for r in requests) else None
        for k in ("prompt", "completion", "cached")
    }


def _outcome(mode, case, evidence, result, events, requests, *, challenge=None):
    measured = [r for r in requests if not r["follow_up"]]
    failed = result["stop"] in {"desktop_error", "desktop_timeout"}
    if challenge is None:
        checks = evaluate(
            case, result.get("answer", ""), evidence.get("output", ""), events, evidence.get("inputs_preserved", False)
        )
        mode_ok = not failed and _mode_ok(mode, events, result, case)
    else:
        checks = challenge.grade(evidence.get("output", ""))
        mode_ok = not failed and challenge.dispatched(mode, events, result)
    ui_ok = (
        not failed
        and not result.get("ui_error")
        and (
            mode != "team"
            or (
                result.get("exit_ok") is True
                and result.get("board_rows", 0) == len(result["tasks"])
                and result.get("restored_agent") == "build"
                and result.get("follow_up", True)
                and result.get("former_member_open", True)
            )
        )
    )
    transport_ok = bool(measured) and all(
        r.get("status") == 200 and not r.get("error") and r.get("model") in {MODEL, "hy4-flash-free"} for r in measured
    )
    format_ok = challenge is None or challenge.validate is None or challenge.validate(evidence.get("output", ""))
    ok = (
        result["stop"] == "idle"
        and format_ok
        and mode_ok
        and ui_ok
        and bool(checks)
        and all(checks.values())
        and transport_ok
        and not result.get("approvals")
        and evidence.get("inputs_preserved", False)
    )
    return {
        "mode": mode,
        "case": case,
        "passed": ok,
        "mode_ok": mode_ok,
        "ui_ok": ui_ok,
        "transport_ok": transport_ok,
        "format_ok": format_ok,
        "score": None if failed else sum(checks.values()),
        "checks": {} if failed else checks,
        "requests": len(measured),
        "usage": _usage(measured),
        "models": sorted({r.get("model", "") for r in measured}),
        "tools": dict(Counter(e["tool"] for e in events if e["ok"])),
        **evidence,
        **result,
    }


def run(mode, case, out, headers, *, timeout=180, cap=45, follow_up=False, challenge=None):
    item = challenge if challenge is not None else CASES[case]
    events = []
    requests = []
    evidence = {}

    @contextmanager
    def setup(project, root):
        if follow_up:
            shutil.copy2(project / "tools/verify_zero_team.py", root / "tools")
        print("trial", mode, case, root, flush=True)
        for folder in ("events", "requests", "data/workspaces/默认项目"):
            (root / folder).mkdir(parents=True)
        work = root / "data/workspaces/默认项目"
        deliveries = getattr(item, "deliveries", {})
        for name, value in item.files.items():
            write(work / name, value)
        shutil.copy2(HERE / "mode_desktop.py", root / "tools/verify_zero_scenario.py")
        _install_guard(root)
        if challenge is not None:
            shutil.copy2(HERE / "mode_box.py", root / "tools")
            (root / "attempts").mkdir()
            _store(root / "public.json", challenge.public)
        _store(
            root / "case.json",
            dict(
                mode=mode,
                model=MODEL,
                prompt=item.prompt(mode),
                timeout=timeout,
                follow_up=follow_up,
                inputs=list(item.files),
                deliveries=deliveries,
                artifact=item.artifact,
                challenge=challenge is not None,
            ),
        )
        gate = secrets.token_urlsafe(24)
        with ThreadingHTTPServer(("127.0.0.1", 0), _handler(root, headers, gate, requests, cap)) as server:
            # 等待尚未结束的转发线程退出再回收临时目录。计时以桌面端的截止时刻为准。
            server.daemon_threads = False
            provider = {
                "provider": "openai",
                "provider_name": "openai",
                "模型名称": MODEL,
                "API_URL": f"http://127.0.0.1:{server.server_port}/v1",
                "API_KEY": gate,
                "认证方式": "bearer",
            }
            _store(
                root / "data/app.config",
                {
                    "General": {"UseSystemKeyring": False, "SecretMode": "none", "AutoCheckUpdate": False},
                    "LLM": {"SelectedModel": "hy", "SavedProviders": {"hy": provider}},
                },
            )
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield
            finally:
                server.shutdown()
                thread.join(timeout=3)
                if (root / "measured.json").is_file():
                    shutil.copy2(root / "measured.json", out / "measured.json")
                for path in (root / "events").glob("*.json"):
                    events.append(json.loads(path.read_bytes()))
                events.sort(key=lambda e: e["time"])
                if challenge is not None:
                    evidence["attempts"] = [
                        json.loads(p.read_bytes()) for p in sorted((root / "attempts").glob("*.json"))
                    ]
                artifact = work / item.artifact
                if deliveries:
                    evidence["output"] = json.dumps(
                        {
                            name: (work / name).read_text(encoding="utf-8") if (work / name).is_file() else ""
                            for name in deliveries
                        },
                        ensure_ascii=False,
                    )
                else:
                    evidence["output"] = artifact.read_text() if item.artifact and artifact.is_file() else ""
                evidence["inputs_preserved"] = all(
                    (work / f).is_file() and (work / f).read_text() == v for f, v in item.files.items()
                )

    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    try:
        result = verify(artifacts=out, scenario=setup, scenario_timeout=timeout + 100)
    except (AssertionError, subprocess.TimeoutExpired) as exc:
        # 保留已发生的调用，崩溃或超时不计为零秒、零分的正常任务。
        result = {
            "elapsed": None,
            "stop": "desktop_timeout" if isinstance(exc, subprocess.TimeoutExpired) else "desktop_error",
        }
        if (out / "measured.json").is_file():
            result = json.loads((out / "measured.json").read_bytes())
            result["ui_error"] = True
        print("desktop failed", type(exc).__name__, str(exc).splitlines()[0][:90] if str(exc) else "", flush=True)
    row = _outcome(mode, case, evidence, result, events, requests, challenge=challenge)
    _store(out / "trace.json", {"requests": requests, "events": events})
    _store(out / "score.json", row)
    print(
        "trial summary",
        {k: row[k] for k in ("mode", "case", "elapsed", "passed", "score", "mode_ok", "usage", "tools", "stop")},
        flush=True,
    )
    return row


def _sequence(rounds):
    """相邻两轮反序运行，避免总让同一模式先跑。每次只启动一个实例。"""
    schedule = (
        ("orders", "team"),
        ("review", "single"),
        ("orders", "subagents"),
        ("review", "threads"),
        ("orders", "single"),
        ("review", "team"),
        ("orders", "threads"),
        ("review", "subagents"),
        ("sql", "subagents"),
        ("sql", "single"),
        ("sql", "threads"),
        ("sql", "team"),
        ("audit", "team"),
        ("audit", "threads"),
        ("audit", "single"),
        ("audit", "subagents"),
    )
    for n in range(rounds):
        for case, mode in reversed(schedule) if n % 2 else schedule:
            yield n + 1, case, mode


def run_matrix(out, headers, *, rounds=1):
    out.mkdir(parents=True, exist_ok=False)
    results = []
    for number, case, mode in _sequence(rounds):
        tag = f"round-{number}-{case}-{mode}"
        score = run(mode, case, out / tag, headers)
        row = {
            k: score[k]
            for k in (
                "case",
                "mode",
                "elapsed",
                "passed",
                "score",
                "mode_ok",
                "ui_ok",
                "transport_ok",
                "requests",
                "usage",
                "stop",
            )
        }
        row["round"] = number
        row["missed"] = [key for key, v in score["checks"].items() if not v]
        results.append(row)
        _store(out / "results.json", results)
        if score["stop"] != "idle" or not score["transport_ok"]:
            break
    return len(results) == rounds * len(CASES) * len(MODES) and all(r["passed"] for r in results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    choices = parser.add_mutually_exclusive_group(required=True)
    choices.add_argument("--mode", choices=MODES)
    choices.add_argument("--matrix", action="store_true", help="串行跑完全部模式和题目。每轮启动 16 次。")
    parser.add_argument("--rounds", type=int, choices=(1, 2), default=1)
    parser.add_argument("--case", choices=CASES)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--follow-up", action="store_true")
    args = parser.parse_args()
    if args.matrix and (args.case or args.follow_up):
        parser.error("--matrix 不与 --case 或 --follow-up 共用")
    if args.mode and (not args.case or args.rounds != 1):
        parser.error("单次运行需要 --mode 与 --case，重复轮次仅用于 --matrix")
    access = os.getenv("DRIFOX_CODEBUDDY_ACCESS_TOKEN")
    if not access:
        parser.error("请提供临时 DRIFOX_CODEBUDDY_ACCESS_TOKEN，仅用于 CodeBuddy HY。")
    from importlib import import_module

    headers = {
        **import_module("plugins.system-providers.providers.codebuddy")._EXTRA_HEADERS,
        "Authorization": f"Bearer {access}",
    }
    if args.matrix:
        passed = run_matrix(args.out, headers, rounds=args.rounds)
    else:
        passed = run(args.mode, args.case, args.out, headers, follow_up=args.follow_up)["passed"]
    if not passed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
