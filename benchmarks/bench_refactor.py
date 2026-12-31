"""DriFox 端到端与局部成本对照。由独立父进程采样，桌面场景强制离屏。

从要测的源码目录运行 python /path/to/bench_refactor.py，支持在修复前的快照上用同一脚本复测。
每个子进程使用空白数据目录，JSON 输出只含数值。对照方法见 refactor-20261231.md。
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import tracemalloc
from importlib import import_module
from pathlib import Path
from statistics import median

import psutil

_CASES = ("tasks", "im", "startup", "idle", "scenes")
_STAGES = ("first_paint", "switch", "scroll", "stream", "history", "layout")


def _measure(operation, times):
    expected = operation()
    wall, cpu = [], []
    for _ in range(times):
        started = time.perf_counter_ns()
        clock = time.process_time_ns()
        value = operation()
        cpu.append(time.process_time_ns() - clock)
        wall.append(time.perf_counter_ns() - started)
        assert value == expected
    gc.collect()
    tracemalloc.start()
    try:
        value = operation()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert value == expected
    return dict(wall_ms=median(wall) / 1e6, cpu_ms=median(cpu) / 1e6, peak_python_bytes=peak)


def _tasks(home):
    import orjson

    from plugins.session_storage.capabilities.db_guard import PluginDBProxy
    from plugins.storage_backend.utils.db_manager import DatabaseManager
    from tests.plugins.test_subagent_threads import AgentThreadStore, runtime

    db = DatabaseManager()
    db.connect(str(home / "probe.sqlite"))
    try:
        store = AgentThreadStore(PluginDBProxy("system-subagent"), "probe")
        manager = runtime.SubAgentManager(None, None, None)
        manager.thread_store = store
        manager.set_task_store(runtime.SubAgentTaskStore(store.db))
        ids = [f"probe-{i}" for i in range(50)]
        for tid in ids:
            store.start(tid, tid, "session", "session", "", "worker", "task", "", "model")
            ok = manager._task_store.save(
                tid, "worker", "task", "finished", f"done-{tid}", session_id="session", event_logs=True
            )
            assert ok
            store.execute_many(
                [
                    (
                        f"INSERT INTO {store.events} (turn_id,kind,payload) VALUES (?,?,?)",
                        (
                            tid,
                            "tool_call",
                            orjson.dumps({"type": "tool_call", "content": f"{tid} {j} " + "正文" * 1000}).decode(),
                        ),
                    )
                    for j in range(200)
                ]
            )
            finished = store.finish_if_drained(tid, f"done-{tid}")
            assert finished

        def poll():
            return manager.get_tasks_status_with_details(ids).content["tasks"]

        assert poll() == [dict(task_id=i, agent="worker", status="finished", result=f"done-{i}") for i in ids]
        assert len(manager.get_tasks_status_with_details(ids[:1], with_log=True).content["tasks"][0]["logs"]) == 200
        return _measure(poll, 7)
    finally:
        db.close()


def _im(home):
    from tools.eol_guard import write_text_keep_eol

    history = import_module("plugins.system-im.services.core.group_history")
    store = history.GroupHistoryStore(home)
    now = int(time.time())
    source = store._path("demo", "room", "bot")
    write_text_keep_eol(
        source,
        "".join(
            json.dumps(
                {
                    "platform": "demo",
                    "chat_id": "room",
                    "message_id": str(i),
                    "user_id": "test",
                    "user_name": "张三",
                    "text": f"{i} " + "本地测试群消息" * 36,
                    "ts": now - 5000 + i,
                },
                ensure_ascii=False,
            )
            + "\n"
            for i in range(5000)
        ),
    )

    def recent():
        rows = store.recent("demo", "room", limit=20, exclude_message_id="4999", account_key="bot")
        assert [x["message_id"] for x in rows] == [str(i) for i in range(4979, 4999)]
        assert "4998 " in history.format_group_context(rows)

    return _measure(recent, 13)


def _child(case):
    home = Path(os.environ["DRIFOX_BENCH_HOME"])
    if home != Path.home() or os.environ.get("QT_QPA_PLATFORM") != "offscreen":
        raise RuntimeError("必须由隔离环境启动")
    from tests._desktop_isolation import isolate_desktop

    isolate_desktop()
    import drifox_zero

    drifox_zero.configure(Path.cwd())
    if case == "scenes":
        from benchmarks import bench_common, bench_scene_fluency

        bench_common.RESULTS_DIR = home
        sys.argv = [
            sys.argv[0],
            "--tag",
            "test",
            "--scenes",
            ",".join(_STAGES),
            "--session-rounds",
            "40",
            "--stream-chars",
            "48000",
            "--rounds",
            "2",
        ]
        return bench_scene_fluency.main()
    result = {"tasks": _tasks, "im": _im}[case](home)
    print("COST", json.dumps(result), flush=True)
    return 0


def _startup(root, data, env):
    """从派生应用进程前计时，到首个对话窗口就绪后的探针输出。"""
    from concurrent.futures import ThreadPoolExecutor

    env.update(DRIFOX_STARTUP_PROBE="1", DRIFOX_STARTUP_PROBE_EXIT_MS="1800")
    command = [sys.executable, "-m", "tests._desktop_isolation", str(root / "main.py")]

    def read(stream, started):
        result = {}
        for line in stream:
            if b"===== STARTUP PROBE =====" in line:
                result["first_window_ms"] = (time.perf_counter() - started) * 1000
            elif line.startswith(b"p5.complete_setup.end "):
                result["setup_ms"] = float(line.split()[-1])
        return result

    with ThreadPoolExecutor(max_workers=1) as pool, tempfile.TemporaryFile() as logs:
        started = time.perf_counter()
        with subprocess.Popen(command, cwd=data, env=env, stdout=subprocess.PIPE, stderr=logs) as child:
            timing = pool.submit(read, child.stdout, started)
            try:
                status = child.wait(timeout=60)
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait()
            result = timing.result(timeout=5)
        if status or len(result) != 2:
            logs.seek(0)
            raise RuntimeError(f"首窗未就绪，退出码 {status}\n{logs.read()[-1800:].decode('utf-8', 'replace')}")
        return result


def _role(proc):
    if proc.name().removesuffix(".exe") == "drifox-servo-host":
        return "servo"
    if "--backend-worker" in proc.cmdline():
        return "worker"
    return "other"


def _run(case, home):
    from tools.perf.benchmark_core import footprint_mb

    root = Path.cwd()
    data = home / ".drifox"
    data.mkdir()
    proxy = "http://127.0.0.1:1"
    loopback = "127.0.0.1,localhost,::1"
    env = dict(
        os.environ,
        HOME=str(home),
        USERPROFILE=str(home),
        DRIFOX_BENCH_HOME=str(home),
        TMPDIR=str(home),
        TEMP=str(home),
        TMP=str(home),
        DRIFOX_DATA_DIR=str(data),
        HTTP_PROXY=proxy,
        HTTPS_PROXY=proxy,
        ALL_PROXY=proxy,
        http_proxy=proxy,
        https_proxy=proxy,
        all_proxy=proxy,
        NO_PROXY=loopback,
        no_proxy=loopback,
        PYTHONUNBUFFERED="1",
        DRIFOX_SERVO_SWEEP="0",
        DRIFOX_NO_CODEBUDDY_REFRESH="1",
        DRIFOX_UI_VISIBLE="0",
        QT_QPA_PLATFORM="offscreen",
        QT_QPA_OFFSCREEN_NO_GLX="1",
        PYTHONPATH=os.pathsep.join(map(str, (root, root / "drifox-zero", root / "fox-runtime/src"))),
    )
    if os.name == "nt":
        env.update(APPDATA=str(home / "Roaming"), LOCALAPPDATA=str(home / "Local"))
    if case == "startup":
        return _startup(root, data, env)
    command = [sys.executable, "-P", str(Path(__file__).resolve()), "--child", case]
    if case == "idle":
        env.update(DRIFOX_STARTUP_PROBE="1", DRIFOX_STARTUP_PROBE_EXIT_MS="26000")
        command = [
            sys.executable,
            "-m",
            "tests._desktop_isolation",
            str(root / "benchmarks/bench_desktop_residency.py"),
            "--child",
            "25",
        ]
    samples, clocks, roles = [], {}, {}
    start = time.monotonic()
    with tempfile.TemporaryFile() as logs:
        with subprocess.Popen(
            command, cwd=data if case == "idle" else root, env=env, stdout=logs, stderr=logs
        ) as child:
            try:
                parent = psutil.Process(child.pid)
                while child.poll() is None:
                    elapsed = time.monotonic() - start
                    if elapsed > 120:
                        raise TimeoutError(case)
                    if case in ("idle", "scenes"):
                        try:
                            processes = [parent, *parent.children(recursive=True)]
                        except psutil.NoSuchProcess:
                            break
                        memory = {}
                        count = 0
                        for proc in processes:
                            try:
                                with proc.oneshot():
                                    t = proc.cpu_times()
                                    if proc.pid not in roles:
                                        roles[proc.pid] = "main" if proc == parent else _role(proc)
                                    name = roles[proc.pid]
                                    mem = (
                                        footprint_mb(proc.pid)
                                        if sys.platform == "darwin"
                                        else proc.memory_info().rss / 2**20
                                    )
                                count += 1
                                clocks[proc.pid] = t.user + t.system
                                memory[name] = memory.get(name, 0) + mem
                            except psutil.Error:
                                continue
                        samples.append(
                            (
                                elapsed,
                                sum(memory.values()),
                                sum(clocks.values()),
                                memory.get("main", 0),
                                memory.get("servo", 0),
                                memory.get("worker", 0),
                                count,
                            )
                        )
                    time.sleep(0.1)
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait()
        logs.seek(0)
        log = logs.read().decode("utf-8", "replace")
        if child.returncode:
            raise RuntimeError(f"{case} 退出码 {child.returncode}\n{log[-1800:]}")
    if not samples:
        return json.loads(next(line[5:] for line in log.splitlines() if line.startswith("COST ")))
    result = {"tree_cpu_s": samples[-1][2], "tree_peak_mib": max(row[1] for row in samples)}
    for role in ("main", "servo", "worker"):
        result[role + "_cpu_s"] = sum(total for pid, total in clocks.items() if roles[pid] == role)
    if case == "idle":
        window = [row for row in samples if 21 <= row[0] <= 25]
        assert len(window) > 20 and "[QtInterval] end=25s" in log
        first, last = window[0], window[-1]
        setup = re.search(r"p5\.complete_setup\.end\s+\S+\s+(\S+)", log)
        assert setup is not None
        result.update(tree_idle_cpu_percent=100 * (last[2] - first[2]) / (last[0] - first[0]), setup_ms=float(setup[1]))
        result["tree_idle_processes"] = median(row[6] for row in window)
        for i, k in ((1, "tree"), (3, "main"), (4, "servo"), (5, "worker")):
            result[k + "_idle_mib"] = median(row[i] for row in window)
        return result
    scenes = json.loads((home / "scene_fluency_test.json").read_bytes())["scenes"]
    for name in _STAGES:
        run = scenes[name]
        if (
            run.get("error")
            or run.get("unmeasured_rounds")
            or not run.get("settled", True)
            or run.get("land_ms", 1) <= 0
        ):
            raise ValueError(f"{name} 没有完整结束")
        for field in (
            "action_ms",
            "frame_p95_ms",
            "long_tasks",
            "land_ms",
            "switch_median_ms",
            "land_median_ms",
            "resize_dispatch_p95_ms",
            "feed_ms",
        ):
            if field in run:
                result[name + "_" + field] = run[field]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", nargs="*", default=list(_CASES))
    parser.add_argument("--child", choices=_CASES, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not __debug__:
        parser.error("保留断言以校验测量结果")
    if args.child:
        return _child(args.child)
    if not (Path.cwd() / "plugins/qt_frontend").is_dir() or not set(args.cases) <= set(_CASES):
        parser.error("请在 DriFox 源码根目录运行，可选场景 " + ", ".join(_CASES))
    sys.path.insert(0, str(Path.cwd()))
    report: dict[str, object] = {"memory": "phys_footprint" if sys.platform == "darwin" else "rss"}
    for case in args.cases:
        with tempfile.TemporaryDirectory(prefix="dfb-", dir="/tmp" if sys.platform == "darwin" else None) as home:
            report[case] = _run(case, Path(home))
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
