"""四种原生协作路径的同模型桌面基准。仅显式 --live 才连接 CodeBuddy HY 免费模型。"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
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
        def log_message(self, *_):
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
                body.setdefault("stream_options", {"include_usage": True})
            with lock:
                if len(records) >= cap:
                    write(root / "aborted", "request_limit")
                    self.send_error(429)
                    return
                rec = dict(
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


def _mode_ok(mode, events, result):
    successes = [e for e in events if e["ok"]]
    children = lambda name: {e["child"] for e in successes if e["tool"] == name and e.get("child")}
    sub = children("subagent")
    threads = children("create_thread")
    tasks = result["tasks"]
    if mode == "single":
        return not any((tasks, threads, sub, result["sub_finished"], result["members"])) and all(
            e["session"] == result["parent"] and not e["sub"] for e in successes
        )
    if mode == "subagents":
        return len(sub.intersection(result["sub_finished"])) >= 2 and not threads and not tasks
    if mode == "threads":
        return (
            len(threads.intersection(children("read_thread"))) >= 2
            and any(e["tool"] == "wait_threads" for e in successes)
            and not sub
            and not tasks
        )
    return (
        not threads
        and not sub
        and {"build", "review"} <= {t["owner"] for t in tasks}
        and all(t["status"] == "completed" for t in tasks)
    )


def run(mode, case, out, headers, *, timeout=180, cap=45, follow_up=False):
    item = CASES[case]
    events = []
    requests = []
    evidence = {}

    @contextmanager
    def setup(project, root):
        del project
        print("trial", mode, case, root, flush=True)
        for folder in ("events", "requests", "data/workspaces/默认项目"):
            (root / folder).mkdir(parents=True)
        work = root / "data/workspaces/默认项目"
        for name, value in item.files.items():
            write(work / name, value)
        shutil.copy2(HERE / "mode_desktop.py", root / "tools/verify_zero_scenario.py")
        _install_guard(root)
        _store(
            root / "case.json",
            dict(mode=mode, model=MODEL, prompt=item.prompt(mode), timeout=timeout, follow_up=follow_up),
        )
        gate = secrets.token_urlsafe(24)
        with ThreadingHTTPServer(("127.0.0.1", 0), _handler(root, headers, gate, requests, cap)) as server:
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
                for path in (root / "events").glob("*.json"):
                    events.append(json.loads(path.read_bytes()))
                events.sort(key=lambda e: e["time"])
                artifact = work / "totals.csv"
                evidence["output"] = artifact.read_text() if artifact.exists() else ""
                evidence["inputs_preserved"] = all(
                    (work / f).is_file() and (work / f).read_text() == v for f, v in item.files.items()
                )

    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    result = verify(artifacts=out, scenario=setup, scenario_timeout=timeout + 100)
    measured = [r for r in requests if not r["follow_up"]]
    tokens = {
        k: sum(r[k] for r in measured) if measured and all(r.get(k) is not None for r in measured) else None
        for k in ("prompt", "completion", "cached")
    }
    checks = evaluate(case, result["answer"], evidence["output"], events, evidence["inputs_preserved"])
    mode_ok = _mode_ok(mode, events, result)
    ok = (
        result["stop"] == "idle"
        and mode_ok
        and all(checks.values())
        and all(r.get("status") == 200 and not r.get("error") for r in measured)
    )
    row = {
        "mode": mode,
        "case": case,
        "passed": ok,
        "mode_ok": mode_ok,
        "score": sum(checks.values()),
        "checks": checks,
        "requests": len(measured),
        "usage": tokens,
        "models": sorted({r.get("model", "") for r in measured}),
        "tools": dict(Counter(e["tool"] for e in events if e["ok"])),
        **evidence,
        **result,
    }
    _store(out / "trace.json", {"requests": requests, "events": events})
    _store(out / "score.json", row)
    print(
        "trial summary",
        {k: row[k] for k in ("mode", "case", "elapsed", "passed", "score", "mode_ok", "usage", "tools", "stop")},
        flush=True,
    )
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--case", choices=CASES, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--follow-up", action="store_true")
    args = parser.parse_args()
    access = os.getenv("DRIFOX_CODEBUDDY_ACCESS_TOKEN")
    if not access:
        parser.error("请提供临时 DRIFOX_CODEBUDDY_ACCESS_TOKEN，仅用于 CodeBuddy HY。")
    from importlib import import_module

    headers = {
        **import_module("plugins.system-providers.providers.codebuddy")._EXTRA_HEADERS,
        "Authorization": f"Bearer {access}",
    }
    run(args.mode, args.case, args.out, headers, follow_up=args.follow_up)


if __name__ == "__main__":
    main()
