"""DriFox 隔离可靠性验收。从仓库根执行 python -m benchmarks.harness.reliability。"""

import argparse
import json
import math
import os
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from benchmarks.harness.local_model import Scenario, check_events, endpoint, require
from benchmarks.harness.resident import prepare
from tools.eol_guard import write_text_keep_eol as write

ROOT = Path(__file__).resolve().parents[2]
CASES = ("default", "small", "rounds", "stall", "timeout", "fault", "kill", "compact", "resident")
DURATIONS = {"smoke": 10, "L1": 600, "L2": 7200, "L3": 86400, "L4": 259200}
FAILURES = {"timeout": "timeout", "stall": "loop_stalled", "rounds": "budget_exhausted"}


def environment(data):
    return {
        **os.environ,
        # 对照工作区也必须加载同一份源码，避免 editable 安装把子进程指回另一个检出目录。
        "PYTHONPATH": os.pathsep.join(map(str, (ROOT, ROOT / "drifox-zero", ROOT / "fox-runtime" / "src"))),
        "PYTHONUTF8": "1",
        "QT_QPA_PLATFORM": "offscreen",
        "DRIFOX_DATA_DIR": str(data),
        "DRIFOX_NO_CODEBUDDY_REFRESH": "1",
        "DRIFOX_SERVO_SWEEP": "0",
        "DRIFOX_WORKER_MAX_LIFETIME_S": "0",
        "DRIFOX_WORKER_MAX_CONTINUATIONS": "8",
        "DRIFOX_MAX_STALLED_ROUNDS": "8",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
    }


def cli_case(folder, kind, rounds):
    count = {
        "default": 3,
        "small": 3,
        "stall": 12,
        "timeout": 5,
        "rounds": 6,
        "compact": max(60, rounds),
        "kill": min(rounds, 30),
    }.get(kind, rounds)
    data = folder / "data"
    work = folder / "work"
    prepare(work, count)
    # 默认提示和工具定义会变。用实际文件负载稳定触发多次摘要，避免依赖提示本身挤满上下文。
    if kind == "compact":
        for i in range(count):
            path = work / f"r{i}.txt"
            write(path, path.read_text() + "".join(f"component_{i}_{j} = {i * j}\n" for j in range(24)))
    data.mkdir()
    env = environment(data)
    if kind == "timeout":
        env["DRIFOX_WORKER_MAX_LIFETIME_S"] = "1"
    if kind != "default":
        config = {"模型名称": "local-test", "最大Token": {"compact": 16384, "small": 4096}.get(kind, 128000)}
        if kind == "rounds":
            config["最大循环轮数"] = 3
        write(data / "app.config", json.dumps({"LLM": {"SelectedModel": "probe", "SavedProviders": {"probe": config}}}))
    scenario = Scenario(kind, count)
    reason = FAILURES.get(kind)
    with endpoint() as server:
        server.scenario = scenario

        def invoke(sid=None):
            cmd = [
                sys.executable,
                str(ROOT / "cli.py"),
                "chat",
                "-w",
                str(work),
                "-z",
                "-",
                "--jsonl",
                "--model",
                "local-test",
                "--api-base",
                server.url,
                "--api-key",
                "local-test",
            ]
            if sid:
                cmd.extend(("--resume", sid))
            with subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                cwd=work,
                env=env,
            ) as proc:
                scenario.process = proc
                try:
                    task = "resume-781" if sid else "task-781"
                    if kind == "small":
                        # 确保仅用户消息就超过显式窗口。短输入可能已能在缩减的工具快照下正常执行。
                        task += "\n" + "\n".join(f"constraint-{i}" for i in range(2048))
                    out, err = proc.communicate(task, timeout=240)
                except BaseException:
                    proc.kill()
                    proc.communicate()
                    raise
            events = [json.loads(line) for line in out.splitlines()]
            require(events, err[-1000:])
            if kind == "small":
                require(
                    proc.returncode == 1
                    and scenario.requests == 0
                    and events[-1]["type"] == "turn.failed"
                    and "上下文超限" in events[-1]["error"],
                    events[-1],
                )
                return None
            killed = kind == "kill" and not sid
            if killed:
                require(proc.returncode == (1 if os.name == "nt" else -9), f"强杀退出码错误 {proc.returncode}")
            else:
                require(not scenario.failure, scenario.failure)
                require(proc.returncode == int(bool(reason)), (proc.returncode, events[-1], err[-600:]))
            return check_events(events, scenario, reason, killed)

        sid = invoke()
        if kind == "timeout":
            # 过期后即使已收到下一次调用，也不能再执行它。
            require(scenario.requests == 2, "未触发慢响应")
        elif kind != "small":
            expected = {"rounds": 3, "stall": 10}.get(kind, count)  # 8 次真实执行 + 2 次拦截
            require(scenario.step == expected, f"工具数 {scenario.step}，预期 {expected}")
        if kind in ("fault", "compact", "kill", "default"):
            scenario.resume = True
            require(invoke(sid) == sid and scenario.recovered, "会话恢复失败")
        require(not scenario.failure, scenario.failure)
    if kind == "compact":
        require(scenario.summaries >= 3, "未实际触发多次摘要")
        require(scenario.fallback_seen, "摘要断流后未实际使用本地摘录")
    if kind == "fault":
        require(len(scenario.faults) == 3, "未注入全部网络故障")
    if sid:
        # 从新进程读原始记录，避免当前进程缓存掩盖丢失的写入。
        check = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmarks.harness.resident",
                "verify",
                sid,
                str(1 if kind == "timeout" else scenario.step),
                kind,
            ],
            cwd=work,
            env=env,
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=30,
        )
        require(check.returncode == 0, check.stderr[-1000:])
    integrity(data)
    return dict(
        calls=1 if kind == "timeout" else scenario.step,
        requests=scenario.requests,
        summaries=scenario.summaries,
        local_fallback=scenario.fallback_seen,
        summary_disconnect_step=scenario.partial_step,
        injected_at=scenario.faults,
        recovered=scenario.recovered,
        expected_failure=reason or ("context" if kind == "small" else None),
    )


def integrity(data):
    with closing(sqlite3.connect((data / "sessions.db").as_uri() + "?mode=ro", uri=True)) as db:
        require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "数据库损坏")


def summarize(samples, seconds):
    require(samples, "无资源采样")
    stable = [s for s in samples if s["elapsed_s"] >= min(300, seconds / 4)]
    result: dict[str, Any] = dict(
        samples=len(samples),
        calls=samples[-1]["calls"],
        final=samples[-1],
        rss_peak_mib=max(s["rss_mib"] for s in samples),
        rss_mib_per_hour=None,
        p95_s=sorted(s["latency_s"] for s in samples)[math.ceil(len(samples) * 0.95) - 1],
    )
    violations = []
    if len(stable) >= 20:
        size = min(60, len(stable) // 4)
        for key in ("threads", "handles", "rss_mib"):
            values = [s[key] for s in stable]
            delta = statistics.median(values[-size:]) - statistics.median(values[:size])
            result[key + "_delta"] = round(delta, 3)
            if delta > {"threads": 4, "handles": 8, "rss_mib": 100}[key]:
                violations.append(key)
        if stable[-1]["elapsed_s"] - stable[0]["elapsed_s"] >= 3600:
            slope = statistics.linear_regression([s["elapsed_s"] for s in stable], [s["rss_mib"] for s in stable]).slope
            result["rss_mib_per_hour"] = round(slope * 3600, 3)
            if slope * 3600 > 5:
                violations.append("rss_rate")
    result["violations"] = violations
    return result


def resident_case(folder, seconds, output):
    cmd = [sys.executable, "-m", "benchmarks.harness.resident", str(folder), str(seconds), "4"]
    samples = output / "resident.jsonl"
    log = output / "resident.log"
    # 父进程独立监督，不依赖被测 Qt 线程的定时器。子进程逐回合刷盘。
    with samples.open("xb") as stream, log.open("xb") as errors:
        with subprocess.Popen(cmd, cwd=folder, env=environment(folder / "data"), stdout=stream, stderr=errors) as proc:
            try:
                begin = last = time.monotonic()
                size = 0
                while proc.poll() is None:
                    time.sleep(0.5)
                    now = time.monotonic()
                    if (current := samples.stat().st_size) != size:
                        size, last = current, now
                    require(now - last < 90 and now - begin < seconds + 120, "驻留进程无进展或总时长超限")
            finally:
                if proc.poll() is None:
                    proc.kill()
    require(proc.returncode == 0, f"驻留进程退出 {proc.returncode}，见 {log}")
    with samples.open(encoding="utf-8") as stream:
        records = [json.loads(line) for line in stream]
    require(records and records[-1].get("finished_s", 0) >= seconds, "长测提前退出")
    finished = records.pop()["finished_s"]
    integrity(folder / "data")
    return dict(duration_s=finished, **summarize(records, seconds))


def run_case(kind, output, rounds, seconds):
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="drifox-reliability-") as tmp:
        folder = Path(tmp).resolve()
        result = resident_case(folder, seconds, output) if kind == "resident" else cli_case(folder, kind, rounds)
    return dict(case=kind, passed=not result.get("violations"), wall_s=round(time.monotonic() - start, 3), **result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=CASES, action="append")
    parser.add_argument("--profile", choices=DURATIONS, default="smoke")
    parser.add_argument("--seconds", type=int)
    parser.add_argument("--rounds", type=int, default=200)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    seconds = DURATIONS[args.profile] if args.seconds is None else args.seconds
    if seconds < 1 or args.rounds < 8:
        parser.error("seconds 至少 1，rounds 至少 8")
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="drifox-report-", dir=args.out))
    print(output, flush=True)
    cases = list(dict.fromkeys(args.case or CASES))
    report: dict[str, Any] = dict(
        cases=cases,
        profile=args.profile if args.seconds is None else "custom",
        seconds=seconds,
        rounds=args.rounds,
        python=sys.version,
        platform=sys.platform,
        results=[],
        passed=False,
    )
    path = output / "report.json"

    def checkpoint():
        temp = output / "report.tmp"
        write(temp, json.dumps(report, ensure_ascii=False, indent=2))
        temp.replace(path)

    checkpoint()
    for kind in cases:
        try:
            result = run_case(kind, output, args.rounds, seconds)
        except Exception as exc:
            result = dict(case=kind, passed=False, error=f"{type(exc).__name__} {exc}")
        print(json.dumps(result, ensure_ascii=False), flush=True)
        report["results"].append(result)
        checkpoint()
    report["passed"] = all(r["passed"] for r in report["results"])
    checkpoint()
    return int(not report["passed"])


if __name__ == "__main__":
    raise SystemExit(main())
