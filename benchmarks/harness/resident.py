"""单进程、单后端固定负载长跑。独立子进程便于外部检测整个 Qt 事件循环挂死。"""

import io
import json
import os
import sys
import time
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import psutil

from benchmarks.harness.local_model import (
    REPLAY_REJECTION,
    Scenario,
    check_events,
    endpoint,
    marker,
    require,
    verify_no_steering,
)
from tools.eol_guard import write_text_keep_eol


def verify_history(messages, count, stall=False):
    if stall:
        verify_no_steering(messages)
    results = [m for m in messages if m.get("role") == "tool"]
    require(len(results) == count, f"落库 {len(results)} 条，预期 {count} 条")
    for i, result in enumerate(results):
        require(result.get("tool_call_id") == f"call_{i}", f"落库 ID 错位 {i}")
        rejected = stall and i >= 8
        expected = REPLAY_REJECTION if rejected else marker(0 if stall else i)
        if stall:
            require(result.get("success") is (not rejected), f"落库执行状态错误 {i}")
        require(expected in str(result.get("content")), f"落库内容错误 {i}")


def prepare(work, count):
    work.mkdir()
    for i in range(count):
        write_text_keep_eol(work / f"r{i}.txt", marker(i) + "\n")


def sample(process):
    handles = process.num_handles() if sys.platform == "win32" else process.num_fds()
    return dict(rss_mib=round(process.memory_info().rss / 2**20, 3), threads=process.num_threads(), handles=handles)


def run(directory, seconds, count, output):
    # 子进程独占新目录。拒绝复用提供的已有配置或会话。
    data = directory / "data"
    data.mkdir()
    work = directory / "work"
    prepare(work, count)
    os.chdir(work)
    os.environ.update(
        DRIFOX_DATA_DIR=str(data),
        QT_QPA_PLATFORM="offscreen",
        DRIFOX_NO_CODEBUDDY_REFRESH="1",
        DRIFOX_SERVO_SWEEP="0",
        NO_PROXY="127.0.0.1,localhost",
    )
    from loguru import logger
    from PyQt5.QtCore import QCoreApplication, QEvent
    from PyQt5.QtWidgets import QApplication

    from plugins.cli.entry import _init_headless_backend
    from plugins.cli.cli_oneshot import run_oneshot

    logger.remove()
    logger.add(sys.stderr, level="ERROR")
    app = QApplication([])
    process = psutil.Process()
    with endpoint() as server:
        backend = _init_headless_backend(
            str(work), model_override="local-test", api_base_override=server.url, api_key_override="local-test"
        )
        if backend is None:
            raise RuntimeError("后端初始化失败")
        storage = backend.get_session_storage()
        full_messages = getattr(storage, "get_full_messages", None)
        if not callable(full_messages):
            raise RuntimeError("当前存储不支持读取完整历史")
        start = time.monotonic()
        iteration = 0
        while time.monotonic() - start < seconds or not iteration:
            before = time.monotonic()
            server.scenario = Scenario("resident", count)
            args = SimpleNamespace(
                oneshot="task-781",
                output_schema=None,
                output=io.StringIO(),
                resume=None,
                fork=None,
                json=False,
                jsonl=True,
                workdir=str(work),
            )
            status = run_oneshot(backend, args)
            events = [json.loads(line) for line in args.output.getvalue().splitlines()]
            sid = check_events(events, server.scenario)
            require(status == 0 and server.scenario.step == count, "回合提前退出")
            while backend.session_removal_busy(sid):
                app.processEvents()
                time.sleep(0.01)
            verify_history(full_messages(sid), count)
            backend.create_session(trigger_hook=False)
            # CLI 客户端按 ID 释放会话。只清理本次隔离工作区内已经完成、验证并落盘的任务。
            require(backend.owns_session(sid) and not backend.session_removal_busy(sid), "会话不可释放")
            require(storage.delete(sid), "无法清理已完成的会话记录")
            backend.forget_session(sid)
            require(not backend.owns_session(sid), "未释放会话运行时")
            app.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            iteration += 1
            elapsed = time.monotonic() - start
            record = dict(
                iteration=iteration,
                elapsed_s=round(elapsed, 3),
                latency_s=round(time.monotonic() - before, 3),
                calls=iteration * count,
                **sample(process),
            )
            print(json.dumps(record), file=output, flush=True)
            # 保持每秒最多一个任务，同时处理 Qt 的延迟回收。
            while time.monotonic() - before < 1 and time.monotonic() - start < seconds:
                app.processEvents()
                time.sleep(0.05)
        print(json.dumps({"finished_s": round(time.monotonic() - start, 3)}), file=output, flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "verify":
        from plugins.storage_backend.store.session_store import SessionStore

        store = SessionStore(os.environ["DRIFOX_DATA_DIR"])
        try:
            verify_history(store.get_full_messages(sys.argv[2]), int(sys.argv[3]), sys.argv[4] == "stall")
        finally:
            store.close()
    else:
        with redirect_stdout(sys.stderr):
            run(Path(sys.argv[1]).resolve(), float(sys.argv[2]), int(sys.argv[3]), sys.__stdout__)
