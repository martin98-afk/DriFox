"""后台编译队列的回调故障隔离及监听器重启。"""

import threading

from plugins.extension_host.loaders import batch_preflight, tool_preflight


def test_callback_error_does_not_strand_queued_work(tmp_path, monkeypatch):
    compiler = batch_preflight.BatchCompiler()
    prepared, closed = [], []
    finished = threading.Event()

    def prepare(name, root, files):
        prepared.append((name, threading.current_thread()))

    def fail():
        # 模拟已经提交下一份工作后 Qt 接收方失效。
        compiler.submit("next", tmp_path, {}, finished.set)
        raise RuntimeError("receiver destroyed")

    monkeypatch.setattr(batch_preflight, "prepare", prepare)
    monkeypatch.setattr(tool_preflight, "close_compiler", lambda: closed.append(threading.current_thread()))
    try:
        compiler.submit("first", tmp_path, {}, fail)
        assert finished.wait(2)
    finally:
        compiler.close()
        if prepared:
            prepared[0][1].join(timeout=3)
    worker = prepared[0][1]
    assert prepared == [("first", worker), ("next", worker)]
    assert closed == [worker]


def test_close_retires_old_jobs_without_waiting_for_running_prepare(tmp_path, monkeypatch):
    compiler = batch_preflight.BatchCompiler()
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    workers, callbacks, closed = {}, [], []

    def prepare(name, root, files):
        workers[name] = threading.current_thread()
        if name == "running":
            started.set()
            release.wait(5)

    monkeypatch.setattr(batch_preflight, "prepare", prepare)
    monkeypatch.setattr(tool_preflight, "close_compiler", lambda: closed.append(threading.current_thread()))
    try:
        compiler.submit("running", tmp_path, {}, lambda: callbacks.append("running"))
        assert started.wait(2)
        compiler.submit("queued", tmp_path, {}, lambda: callbacks.append("queued"))
        compiler.close()
        compiler.close()
        compiler.submit("new", tmp_path, {}, finished.set)
        assert finished.wait(2)
    finally:
        compiler.close()
        release.set()
        for worker in tuple(workers.values()):
            worker.join(timeout=3)
    assert not callbacks
    assert set(workers) == {"running", "new"}
    assert workers["running"] is not workers["new"]
    assert len(closed) == 2 and set(closed) == set(workers.values())
