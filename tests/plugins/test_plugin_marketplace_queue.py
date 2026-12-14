# -*- coding: utf-8 -*-
"""回归测试：插件市场任务调度（per-plugin 串行 + 不同插件并行）

背景：安装/更新/启用/禁用/卸载曾共用单 worker 串行队列——一个
git clone 安装进行中，其他插件的启用/禁用只能排队等待；且历史 bug：
多任务共用槽位时后点任务会 quit 先点任务的线程（静默终止）。

现状（MarketplaceController）：per-plugin 串行（同一插件目录互斥）+ 全局并发上限
（_MAX_CONCURRENT_TASKS）。不同插件任务立即并发执行；
busy 由 `_task_for(name)` 决定（前端快照按此渲染），不再依赖行对象状态。
"""

import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent.parent
PLUGIN_MARKETPLACE = ROOT / "plugins" / "plugin-marketplace"
if str(PLUGIN_MARKETPLACE) not in sys.path:
    sys.path.insert(0, str(PLUGIN_MARKETPLACE))


def _wait_until(pred, timeout=6.0, interval=0.02):
    """轮询等待谓词成立（pump 事件循环）"""
    from PyQt5.QtWidgets import QApplication

    deadline = time.time() + timeout
    app = QApplication.instance()
    while time.time() < deadline:
        if app is not None:
            app.processEvents()
        if pred():
            return True
        time.sleep(interval)
    return False


def _new_ctl():
    from ui.controller import MarketplaceController

    ctl = MarketplaceController()
    ctl._record_task_result = lambda *a, **k: None
    return ctl


def test_same_plugin_tasks_run_serially():
    """同一插件多个任务：串行执行，后提交的排队等待"""
    ctl = _new_ctl()
    executed = []

    def make_fn(name, delay):
        def fn():
            time.sleep(delay)
            executed.append(name)
            return True

        return fn

    ctl._submit_task(
        kind="install",
        name="p0",
        fn=make_fn("p0", 0.3),
        busy_text="安装中…",
        status_text="安装中…",
        status_color="gray",
    )
    ctl._submit_task(
        kind="install",
        name="p0",
        fn=make_fn("p0b", 0.05),
        busy_text="安装中…",
        status_text="安装中…",
        status_color="gray",
    )

    assert ctl._task_active is True
    assert len(ctl._task_queue) == 1, f"同插件任务未排队: {ctl._task_queue}"
    assert "p0" in ctl._active_tasks, "首个任务未启动"
    assert ctl._task_for("p0") is not None, "任务期间该插件应保持 busy"

    ok = _wait_until(lambda: not ctl._task_active and len(executed) == 2)
    assert ok, f"任务未全部完成: executed={executed}"
    assert executed == ["p0", "p0b"], f"同插件任务未串行执行: {executed}"

    ctl._cleanup_worker()


def test_different_plugin_tasks_run_in_parallel():
    """不同插件任务：立即并行执行（并发上限 3 内）"""
    ctl = _new_ctl()
    executed = []

    def make_fn(name, delay):
        def fn():
            time.sleep(delay)
            executed.append(name)
            return True

        return fn

    ctl._submit_task(
        kind="install", name="p0", fn=make_fn("p0", 0.4),
        busy_text="安装中…", status_text="安装中…", status_color="gray",
    )
    ctl._submit_task(
        kind="disable", name="p1", fn=make_fn("p1", 0.05),
        busy_text="禁用中…", status_text="禁用中…", status_color="gray",
    )
    ctl._submit_task(
        kind="enable", name="p2", fn=make_fn("p2", 0.05),
        busy_text="启用中…", status_text="启用中…", status_color="gray",
    )

    assert len(ctl._task_queue) == 0, f"不同插件任务不应排队: {ctl._task_queue}"
    assert len(ctl._active_tasks) == 3, f"不同插件任务未并行: {ctl._active_tasks}"
    assert ctl._task_active is True
    assert all(ctl._task_for(f"p{i}") is not None for i in range(3)), "任务期间应保持 busy"

    ok = _wait_until(lambda: not ctl._task_active and len(executed) == 3)
    assert ok, f"任务未全部完成: executed={executed}"
    assert set(executed) == {"p0", "p1", "p2"}

    ctl._cleanup_worker()


def test_concurrent_cap_queues_overflow():
    """超过并发上限（3）的任务按 FIFO 等待，完成后自动补位启动"""
    ctl = _new_ctl()
    executed = []
    import threading

    done_evt = threading.Event()

    def make_fn(name):
        def fn():
            done_evt.wait(5)
            executed.append(name)
            return True

        return fn

    for i in range(5):
        ctl._submit_task(
            kind="install", name=f"p{i}", fn=make_fn(f"p{i}"),
            busy_text="安装中…", status_text="安装中…", status_color="gray",
        )

    assert len(ctl._active_tasks) == 3, f"并发上限未生效: {ctl._active_tasks}"
    assert len(ctl._task_queue) == 2, f"超限任务未排队: {ctl._task_queue}"

    done_evt.set()
    ok = _wait_until(lambda: not ctl._task_active and len(executed) == 5)
    assert ok, f"排队任务未全部完成: executed={executed}"
    assert set(executed) == {f"p{i}" for i in range(5)}

    ctl._cleanup_worker()


def test_completion_does_not_reset_queued_rows(monkeypatch):
    """一个任务完成时，排队中任务仍保持 busy（不会被完成回调清掉）"""
    from ui.installer import PluginInstaller

    monkeypatch.setattr(PluginInstaller, "get_installed_map", lambda self, use_cache=True: {})
    monkeypatch.setattr(PluginInstaller, "get_status_map", lambda self, use_cache=True: {})
    monkeypatch.setattr(PluginInstaller, "get_manifest_map", lambda self: {})

    ctl = _new_ctl()
    ctl._record_task_result = lambda *a, **k: None

    def idle_fn():
        return True

    tasks = {}
    for name in ("p0", "p1", "p2"):
        tasks[name] = {
            "kind": "install",
            "name": name,
            "fn": idle_fn,
            "busy_text": "安装中…",
            "status_text": "安装中…",
            "status_color": "gray",
            "meta": None,
            "keep_disabled": False,
            "reload_ui": False,
            "token": None,
            "cancellable": False,
            "progress": None,
            "progress_text": "",
        }
    ctl._active_tasks["p0"] = tasks["p0"]
    ctl._task_queue = [tasks["p1"], tasks["p2"]]
    ctl._task_active = True

    ctl._on_task_done(tasks["p0"], True)

    assert ctl._task_for("p1") is not None, "排队中的 p1 被完成回调清掉了 busy"
    assert ctl._task_for("p2") is not None, "排队中的 p2 被完成回调清掉了 busy"
    assert ctl._task_for("p0") is None, "完成的任务 p0 不应再被当成 busy"

    ok = _wait_until(lambda: not ctl._task_active)
    assert ok, "剩余任务未完成"
    ctl._cleanup_worker()


def test_task_fn_prewarms_state_cache(monkeypatch):
    """任务函数包装：执行后预热 installed/status 缓存"""
    from ui.controller import MarketplaceController
    from ui.installer import PluginInstaller

    calls = {"inst": 0, "status": 0}

    def fake_inst(self, use_cache=True):
        calls["inst"] += 1
        return {}

    def fake_status(self, use_cache=True):
        calls["status"] += 1
        return {}

    monkeypatch.setattr(PluginInstaller, "get_installed_map", fake_inst)
    monkeypatch.setattr(PluginInstaller, "get_status_map", fake_status)

    inner_called = []

    def inner():
        inner_called.append(1)
        return True

    wrapped = MarketplaceController._wrapped_task_fn(inner)
    assert wrapped() is True, "包装函数必须透传任务结果"
    assert inner_called == [1], "任务函数必须被调用"
    assert calls["inst"] == 1, f"未预热 installed 缓存: {calls}"
    assert calls["status"] == 1, f"未预热 status 缓存: {calls}"


def test_task_fn_prewarm_failure_tolerated(monkeypatch):
    """预热失败不影响任务结果（异常吞掉，主线程回调自行兜底扫描）"""
    from ui.controller import MarketplaceController
    from ui.installer import PluginInstaller

    def boom(self, use_cache=True):
        raise OSError("disk error")

    monkeypatch.setattr(PluginInstaller, "get_installed_map", boom)
    monkeypatch.setattr(PluginInstaller, "get_status_map", boom)

    def inner():
        return True

    wrapped = MarketplaceController._wrapped_task_fn(inner)
    assert wrapped() is True, "预热异常不得影响任务结果"
