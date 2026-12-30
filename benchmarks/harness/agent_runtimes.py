"""按 AB / BA 交替回放主会话，检查运行时身份、真实工具副作用、历史和跨运行时续聊。"""

import argparse
import io
import json
import math
import os
import random
import re
import statistics
import sys
import tempfile
import time
from contextlib import chdir, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from benchmarks.harness.efficiency import CASES, FILES, Trial
from benchmarks.harness.local_model import Scenario, check_events, endpoint, isolated_backend, require
from benchmarks.harness.resident import prepare, verify_history
from benchmarks.harness.reference_driver import install_reference
from tools.eol_guard import write_text_keep_eol

DRIVERS = ("benchmark-reference", "fox-runtime")
EXPECTED = {
    "answer": [],
    "read": ["read"],
    "search": ["grep"],
    "parallel": ["read"] * 3,
    "compare": ["read"] * 3,
    "symbols": ["read"],
    "edit": ["read", "edit"],
}


def canonical(payloads):
    # 保留跨消息的引用关系和顺序，屏蔽随机引用以及发送时刻钩子里的秒级时间。
    ids = {}

    def rename(match):
        value = match.group()
        return ids.setdefault(value, f"{match[1]}{len(ids)}")

    text = json.dumps(payloads, ensure_ascii=False, sort_keys=True)
    text = re.sub(
        r"(?<=<pre-user-message-hook>\\n)\d{4}-\d\d-\d\d \d\d:\d\d:\d\d(?=\\n</pre-user-message-hook>)", "<clock>", text
    )
    return re.sub(r"(call_[a-z]+_|ref=R)[0-9a-f]{10,32}\b", rename, text)


class CaptureTrial(Trial):
    payloads: list[dict]

    def reply(self, body):
        self.payloads.append(body)
        return super().reply(body)


class Output(io.StringIO):
    first_text = None

    def write(self, text):
        if self.first_text is None and '"text.delta"' in text:
            self.first_text = time.perf_counter_ns()
        return super().write(text)


def summary(samples):
    ordered = sorted(samples)
    return {
        "median": round(statistics.median(ordered), 4),
        "p95": round(ordered[math.ceil(0.95 * len(ordered)) - 1], 4),
    }


def describe(rows):
    return {key: summary([row[key] for row in rows]) for key in ("elapsed_ms", "cpu_ms", "first_text_ms")}


def paired(rows):
    """以完整七题为重采样单位，保留各题在当轮的配对与系统负载。"""
    diffs = []
    for left, right in zip(rows[::2], rows[1::2], strict=True):
        assert left["case"] == right["case"]
        by_id = {r["runtime"]: r["elapsed_ms"] for r in (left, right)}
        diffs.append(by_id["fox-runtime"] - by_id["benchmark-reference"])
    blocks = [diffs[i : i + len(CASES)] for i in range(0, len(diffs), len(CASES))]
    rng = random.Random(20261227)
    medians = sorted(
        statistics.median([d for group in rng.choices(blocks, k=len(blocks)) for d in group]) for _ in range(5000)
    )
    return dict(
        pairs=len(diffs),
        fox_faster=sum(d < 0 for d in diffs),
        fox_minus_reference_median_ms=round(statistics.median(diffs), 4),
        bootstrap_95_ms=[round(medians[i], 4) for i in (124, 4874)] if len(blocks) > 1 else None,
    )


def loop_cost(drivers, count):
    from threading import Event
    from plugins.conversation_engine.contracts.agent_runtime import RuntimeServices

    result = {}
    for rounds in (1, 6, 33):
        times = {key: [] for key in DRIVERS}
        for i in range(count + 10):
            for key in DRIVERS[:: (-1 if i % 2 else 1)]:
                done = Event()
                errors = []
                seen = []

                def reply(messages, tools):
                    seen.append(1)
                    calls = [] if len(seen) == rounds else [dict(id=str(len(seen)), name="read", arguments={})]
                    return dict(text="" if calls else "ok", calls=calls, usage={})

                def close(error=""):
                    errors.append(error)
                    done.set()

                services = RuntimeServices(
                    lambda _: None,
                    lambda *_: dict(ok=True, content="ok"),
                    None,
                    lambda: False,
                    None,
                    reply,
                    list,
                    close,
                    lambda *_: {},
                )
                config = dict(
                    session_id="bench",
                    turn_id=str(i),
                    temporary=True,
                    messages=[dict(role="user", content="run")],
                    tools=[dict(name="read")],
                    native=[],
                    state={},
                )
                start = time.perf_counter_ns()
                session = drivers[key].create_session(config, services)
                session.start()
                try:
                    require(done.wait(10) and errors == [""] and len(seen) == rounds, f"执行轮数不符 {errors}")
                finally:
                    session.dispose()
                elapsed = time.perf_counter_ns() - start
                if i >= 10:
                    times[key].append(elapsed / 1000)
        result[str(rounds)] = {key: summary(values) for key, values in times.items()}
    return result


def compare(base, repeats, long_steps, faults):
    work = base / "work"
    from fox_runtime import AgentEngine
    from loguru import logger
    from PyQt5.QtWidgets import QApplication

    from plugins.cli.cli_oneshot import run_oneshot
    from plugins.conversation_engine.registries.agent_runtime_registry import AgentRuntimeRegistry, runtime_options
    from plugins.foundation.infra import dispatch
    from plugins.foundation.utils.config import Settings

    logger.remove()
    logger.add(sys.stderr, level="ERROR")
    app = QApplication([])
    calls = []
    real_run = AgentEngine.run

    async def watch(engine, session, **kwargs):
        result = await real_run(engine, session, **kwargs)
        calls.append((session.session_id, result.status.value, result.steps))
        return result

    with endpoint() as server, patch.object(AgentEngine, "run", watch), isolated_backend(work, server) as backend:
        require(set(DRIVERS) <= {row["value"] for row in runtime_options()}, "Fox 未注册")
        cfg = Settings.get_instance()
        storage = backend.get_session_storage()
        drivers = AgentRuntimeRegistry.get_instance().drivers()

        def run(key, prompt, scenario, resume=None, *, default=None):
            cfg.llm_agent_runtime.value = default or key
            server.scenario = scenario
            output = Output()
            args = SimpleNamespace(
                oneshot=prompt,
                output_schema=None,
                output=output,
                resume=resume,
                fork=None,
                json=False,
                jsonl=True,
                workdir=str(work),
            )
            calls.clear()
            start = time.perf_counter_ns()
            cpu = time.process_time_ns()
            status = run_oneshot(backend, args)
            cpu = time.process_time_ns() - cpu
            elapsed = time.perf_counter_ns() - start
            events = [json.loads(line) for line in output.getvalue().splitlines()]
            sid = events[0]["session_id"]
            require(not scenario.failure and status == 0, (key, scenario.failure, events[-1]))
            require(events[-1]["type"] == "turn.completed" and all(e["session_id"] == sid for e in events), events)
            require(sum(e["type"].startswith("turn.") for e in events) == 2, "重复终态")
            require(dispatch.wait_for(lambda: not backend.session_removal_busy(sid), 10000), "会话未释放")
            app.processEvents()
            if key == "fox-runtime":
                require(len(calls) == 1 and calls[0][:2] == (sid, "completed"), ("Fox 未实际运行", calls))
                from tools.fox_audit import runs

                path = base / "data" / "plugin_data" / "fox-runtime" / "runs.sqlite3"
                audit = next(runs(path, session=sid, limit=1))
                require(audit["status"] == "completed", "审计未正常结算")
                finished = [e for e in events if e["type"] == "tool.finished"]
                leases = [e["lease"] for e in audit["events"] if e["kind"] == "lease_consumed"]
                require(len(leases) == len(set(leases)) == len(finished), "实际执行与租约消费不一致")
                require(not any(e["kind"] == "lease_denied" for e in audit["events"]), "意外拒绝租约")
                stages = {entry["stage"] for entry in audit["ledgers"]}
                require({"send", "ui"} <= stages and (not finished or "ingest" in stages), "账本缺少阶段")
                require(any(n["kind"] == "answer" for n in audit["evidence"]["nodes"]), "缺少回复证据")
                if finished:
                    require(
                        any(e["relation"] == "in_context" for e in audit["evidence"]["edges"]), "缺少工具与回答关联"
                    )
            else:
                require(not calls, "测试基准调用了 Fox")
            if output.first_text is None:
                raise AssertionError("缺失流式文本")
            row = dict(
                runtime=key, elapsed_ms=elapsed / 1e6, cpu_ms=cpu / 1e6, first_text_ms=(output.first_text - start) / 1e6
            )
            return sid, events, row

        def release(sid):
            backend.create_session(trigger_hook=False)
            require(storage.delete(sid), "未清除测试会话")
            backend.forget_session(sid)
            app.processEvents()

        def sample(key, case):
            for name, value in FILES.items():
                write_text_keep_eol(work / name, value)
            task, expected = CASES[case]
            trial = CaptureTrial(base, case, "local-test", None)
            trial.payloads = []
            sid, events, row = run(key, task, trial)
            tools = [e for e in events if e["type"] == "tool.finished"]
            require([e["name"] for e in tools] == EXPECTED[case] and all(e["success"] for e in tools), (case, tools))
            require(events[-1]["content"].strip() == expected, (case, events[-1]))
            require(len(trial.rounds) == (2 if case == "edit" else 1), (case, trial.rounds))
            for name, value in FILES.items():
                if case == "edit" and name == "config.ini":
                    value = value.replace("retries=3", "retries=5")
                require((work / name).read_bytes() == value.encode(), (case, name))
            messages = storage.get_full_messages(sid)
            require(messages and messages[-1]["content"].strip() == expected, (case, messages[-1:]))
            require(sum(m["role"] == "tool" for m in messages) == len(tools), (case, "工具落库不一致"))
            row.update(case=case, requests=len(trial.rounds), tools=len(tools))
            # 并发读可能交错，逐 ID 验证先开始再结束，串行步骤仍逐事件对比。
            pending = {}
            finished = set()
            trace = []
            for event in events:
                kind = event["type"]
                # 流式编辑会先给出 loading 占位，仍将其纳入事件比较。
                if kind == "tool.started" and event["arguments"] != {"_status": "loading"}:
                    cid = event["call_id"]
                    require(cid and cid not in pending and cid not in finished, (case, "重复工具调用", events))
                    pending[cid] = event["name"]
                elif kind == "tool.finished":
                    cid = event["call_id"]
                    require(pending.pop(cid, None) == event["name"], "工具结果无法匹配")
                    finished.add(cid)
                trace.append(
                    (kind, event.get("text"), event.get("name"), json.dumps(event.get("arguments"), sort_keys=True))
                )
            require(not pending, "存在未结束的工具调用")
            if case in ("parallel", "compare"):
                require(all(t[0].startswith("tool.") for t in trace[1:7]), "并行批次中混入非工具事件")
                trace[1:7] = sorted(trace[1:7])
            signature = (trace, [(m["role"], m.get("name")) for m in messages])
            release(sid)
            return row, signature, canonical(trial.payloads)

        rows = []
        for i in range(repeats + 1):
            order = DRIVERS if i % 2 else DRIVERS[::-1]
            for case in CASES:
                left, right = [sample(key, case) for key in order]
                require(left[1] == right[1], ("回放事件不一致", case, left[1], right[1]))
                if i:
                    x, y = left[2], right[2]
                    if x != y:
                        j = next((k for k, (a, b) in enumerate(zip(x, y)) if a != b), min(len(x), len(y)))
                        raise AssertionError((case, "请求不同", x[max(0, j - 40) : j + 60], y[max(0, j - 40) : j + 60]))
                    rows.extend((left[0], right[0]))
        cross = []
        for key, other in (DRIVERS, DRIVERS[::-1]):
            scenario = Scenario("fault" if faults else "resident", long_steps)
            sid, events, _ = run(key, "task-781", scenario)
            check_events(events, scenario)
            if faults:
                require(len(scenario.faults) == 3 and scenario.requests == long_steps + 4, "故障注入或重试次数不符")
            verify_history(storage.get_full_messages(sid), long_steps)
            # 覆盖全局设置并落库，让 CLI 重新从存储恢复该会话。
            session = backend.get_current_session()
            session.metadata["agent_runtime"] = other
            require(storage.save(session.to_dict(consolidated=False)), "会话偏好保存失败")
            scenario.resume = True
            same, events, _ = run(other, "resume-781", scenario, sid, default=key)
            require(storage.get(sid)["metadata"]["agent_runtime"] == other, "运行时选择丢失")
            check_events(events, scenario)
            require(same == sid and scenario.recovered, "换运行时后历史丢失")
            verify_history(storage.get_full_messages(sid), long_steps)
            cross.append(dict(start=key, resume=other, tool_calls=long_steps, injected_at=scenario.faults, passed=True))
            release(sid)

        with patch.object(AgentEngine, "run", real_run):
            loop_us = loop_cost(drivers, 500)
        result = {
            "repeats": repeats,
            "warmup_pairs_per_case": 1,
            "measured_turns": len(rows),
            "paired": paired(rows),
            "cross_resume": cross,
            "overall": {key: describe([r for r in rows if r["runtime"] == key]) for key in DRIVERS},
            "cases": {
                case: {key: describe([r for r in rows if r["case"] == case and r["runtime"] == key]) for key in DRIVERS}
                for case in CASES
            },
            "loop_us": loop_us,
            "samples": rows,
        }
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=20)
    parser.add_argument("--long-steps", type=int, default=34)
    parser.add_argument("--faults", action="store_true", help="在续聊验证中注入两次 503 和一次断连")
    parser.add_argument("--out", type=Path, help="保存 JSONL，首行为汇总，随后每行为一次实测")
    args = parser.parse_args()
    require(args.repeats > 0 and args.long_steps > 0, "样本数须为正")
    require(not args.faults or args.long_steps >= 4, "注入故障至少需要四步")
    with tempfile.TemporaryDirectory() as tmp, redirect_stdout(sys.stderr):
        base = Path(tmp).resolve()
        data = base / "data"
        data.mkdir()
        install_reference(data)
        prepare(base / "work", args.long_steps)
        os.environ.update(
            DRIFOX_DATA_DIR=str(data),
            QT_QPA_PLATFORM="offscreen",
            DRIFOX_NO_CODEBUDDY_REFRESH="1",
            DRIFOX_SERVO_SWEEP="0",
            NO_PROXY="127.0.0.1,localhost",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            USER="tester",
            LOGNAME="tester",
            USERNAME="tester",
        )
        with chdir(base / "work"):
            result = compare(base, args.repeats, args.long_steps, args.faults)
            from plugins.extension_host.loaders import _code_cache

            _code_cache.flush()
    if args.out:
        raw = [{k: v for k, v in result.items() if k != "samples"}, *result["samples"]]
        write_text_keep_eol(args.out, "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in raw))
    del result["samples"]
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
