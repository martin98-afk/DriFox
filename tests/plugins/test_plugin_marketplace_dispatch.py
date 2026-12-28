# -*- coding: utf-8 -*-
"""回归测试：插件市场分道调度（本地操作独立通道 + 优先级 + 排队态）

背景：安装/更新/卸载/启用/禁用曾共用一个 3 槽 FIFO 队列，且「全部更新」会把
整批下载任务一次性塞进队列。点批量更新后再卸载，卸载排在几十个下载任务队尾，
卡片还一直显示「卸载中…」（排队与进行中共用文案），且提交时就先拆了 UI。

覆盖：
1. 本地操作（卸载/启用/禁用）走独立通道，下载占满槽位时仍立即启动
2. 本地通道有独立并发上限，超出的本地操作排队
3. 手动安装/更新优先于批量更新任务
4. 排队中任务 payload 标 queued、可取消；取消后出队解除 busy
5. 对正在下载的同插件点卸载：自动取消下载，卸载在其退出后接上
6. 卸载/禁用不在提交时拆 UI，任务真正开始执行时才在主线程卸载
"""

import os
import sys
import threading
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent.parent
PLUGIN_MARKETPLACE = ROOT / "plugins" / "plugin-marketplace"
if str(PLUGIN_MARKETPLACE) not in sys.path:
    sys.path.insert(0, str(PLUGIN_MARKETPLACE))


def _pump(seconds=0.2):
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    deadline = time.time() + seconds
    while time.time() < deadline:
        if app is not None:
            app.processEvents()
        time.sleep(0.01)


def _wait_until(pred, timeout=6.0, interval=0.02):
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    deadline = time.time() + timeout
    while time.time() < deadline:
        if app is not None:
            app.processEvents()
        if pred():
            return True
        time.sleep(interval)
    return False


def _new_ctl(monkeypatch):
    from ui.controller import MarketplaceController
    from ui.installer import PluginInstaller

    monkeypatch.setattr(PluginInstaller, "get_installed_map", lambda self, use_cache=True: {})
    monkeypatch.setattr(PluginInstaller, "get_status_map", lambda self, use_cache=True: {})
    ctl = MarketplaceController()
    ctl._record_task_result = lambda *a, **k: None
    return ctl


def _blocking_fn(evt):
    def fn():
        evt.wait(5)
        return True

    return fn


def _submit_blocking(ctl, kind, name, evt):
    ctl._submit_task(
        kind=kind,
        name=name,
        fn=_blocking_fn(evt),
        busy_text="下载中…",
        status_text="下载中…",
        status_color="gray",
    )


def test_local_task_starts_even_when_downloads_full(monkeypatch):
    """下载池 3 槽占满时，卸载等本地操作仍立即启动，不排队等下载"""
    ctl = _new_ctl(monkeypatch)
    evts = [threading.Event() for _ in range(3)]
    for i, evt in enumerate(evts):
        _submit_blocking(ctl, "install", f"p{i}", evt)

    assert len(ctl._active_tasks) == 3, f"下载池应占满 3 槽: {list(ctl._active_tasks)}"

    local_evt = threading.Event()
    _submit_blocking(ctl, "uninstall", "u0", local_evt)
    assert "u0" in ctl._active_tasks, "卸载应走独立通道立即启动，不得排在下载后面"
    assert not any(t.get("name") == "u0" for t in ctl._task_queue), "卸载不应在队列里"

    for evt in evts:
        evt.set()
    local_evt.set()
    assert _wait_until(lambda: not ctl._task_active), "任务未全部结束"
    ctl._cleanup_worker()


def test_local_channel_has_own_cap(monkeypatch):
    """本地通道独立并发上限：超出者在排队，不占下载槽位"""
    import ui.controller as controller_mod

    ctl = _new_ctl(monkeypatch)
    cap = controller_mod._MAX_CONCURRENT_LOCAL_TASKS
    evts = [threading.Event() for _ in range(cap)]
    for i, evt in enumerate(evts):
        _submit_blocking(ctl, "disable", f"d{i}", evt)
    assert len(ctl._active_tasks) == cap

    extra_evt = threading.Event()
    _submit_blocking(ctl, "uninstall", "u-extra", extra_evt)
    assert "u-extra" not in ctl._active_tasks, f"本地通道应上限 {cap}"
    assert any(t.get("name") == "u-extra" for t in ctl._task_queue), "超出上限的本地任务应排队"

    for evt in evts:
        evt.set()
    extra_evt.set()
    assert _wait_until(lambda: not ctl._task_active), "任务未全部结束"
    ctl._cleanup_worker()


def test_manual_update_overtakes_batch_updates(monkeypatch):
    """池满时手动更新排到批量更新前面：批量任务不堵手动操作"""
    ctl = _new_ctl(monkeypatch)
    evts = [threading.Event() for _ in range(3)]
    for i, evt in enumerate(evts):
        _submit_blocking(ctl, "install", f"p{i}", evt)

    batch_evts = [threading.Event() for _ in range(2)]
    for i, evt in enumerate(batch_evts):
        ctl._submit_task(
            kind="update", name=f"b{i}", fn=_blocking_fn(evt),
            busy_text="下载中…", batch=True,
        )
    manual_evt = threading.Event()
    ctl._submit_task(
        kind="update", name="m0", fn=_blocking_fn(manual_evt),
        busy_text="下载中…", batch=False,
    )

    # 放行一个下载槽 → 下一个启动的必须是手动更新，而不是先入队的批量更新
    evts[0].set()
    assert _wait_until(lambda: "m0" in ctl._active_tasks), f"手动更新未优先启动: {list(ctl._active_tasks)}"
    assert "b0" not in ctl._active_tasks and "b1" not in ctl._active_tasks, "批量更新不应抢占手动更新"

    for evt in evts[1:] + [manual_evt] + batch_evts:
        evt.set()
    assert _wait_until(lambda: not ctl._task_active), "任务未全部结束"
    ctl._cleanup_worker()


def test_queued_payload_and_cancel(monkeypatch):
    """排队中的任务标记 queued，可取消；取消后出队并解除 busy"""
    ctl = _new_ctl(monkeypatch)
    evts = [threading.Event() for _ in range(3)]
    for i, evt in enumerate(evts):
        _submit_blocking(ctl, "install", f"p{i}", evt)

    queued_evt = threading.Event()
    ctl._submit_task(
        kind="install", name="p3", fn=_blocking_fn(queued_evt),
        busy_text="安装中…",
    )
    assert any(t.get("name") == "p3" for t in ctl._task_queue), "p3 应排队"

    payload = ctl._plugin_payload({"name": "p3", "version": "1.0.0"})
    assert payload["busy"] and payload["queued"], f"排队任务应标 queued: {payload}"
    assert payload["cancellable"], "排队任务应可取消"

    running = ctl._plugin_payload({"name": "p0", "version": "1.0.0"})
    assert running["busy"] and not running["queued"], "运行中任务不得标 queued"

    assert ctl._cancel_task("p3"), "排队任务应能取消"
    assert not any(t.get("name") == "p3" for t in ctl._task_queue), "取消后应出队"
    payload = ctl._plugin_payload({"name": "p3", "version": "1.0.0"})
    assert not payload["busy"], "取消后应解除 busy"

    for evt in evts:
        evt.set()
    queued_evt.set()
    assert _wait_until(lambda: not ctl._task_active), "任务未全部结束"
    ctl._cleanup_worker()


def test_uninstall_cancels_same_plugin_download(monkeypatch):
    """正在下载的插件被点卸载：下载任务被取消，卸载随后接上"""
    from ui import cancel as cancel_mod
    from ui.installer import PluginInstaller

    ctl = _new_ctl(monkeypatch)
    meta = {"name": "demo", "version": "1.0.0", "description": "x"}
    ctl._all_plugins = [meta]

    started = threading.Event()
    gate = threading.Event()

    def install_fn():
        started.set()
        gate.wait(5)
        cancel_mod.check()  # 取消后抛 InstallCancelled
        return True

    ctl._submit_task(kind="install", name="demo", fn=install_fn, busy_text="安装中…")
    ctl._mark_cancellable("demo")
    assert started.wait(3), "下载任务未启动"
    assert "demo" in ctl._active_tasks

    uninstall_calls = []
    monkeypatch.setattr(PluginInstaller, "uninstall", lambda self, n: uninstall_calls.append(n) or True)
    import ui.installer as installer_mod

    unload_calls = []
    monkeypatch.setattr(
        installer_mod, "plugin_control",
        lambda: {"unload_ui": lambda name, timeout=10.0: unload_calls.append(name) or True},
    )

    res = ctl.uninstall("demo")
    assert res["ok"]

    task = ctl._active_tasks.get("demo")
    assert task is not None and task["token"].cancelled, "下载任务应被置取消位"
    assert task.get("superseded"), "被卸载取代的任务应标 superseded"
    assert not unload_calls, "下载未退出前不得提前卸载 UI"

    gate.set()
    assert _wait_until(lambda: "demo" in uninstall_calls), f"卸载未在下载退出后执行: {uninstall_calls}"
    assert unload_calls == ["demo"], f"卸载开始时应先卸载 UI: {unload_calls}"
    assert _wait_until(lambda: not ctl._task_active), "任务未全部结束"
    ctl._cleanup_worker()


def test_uninstall_does_not_unload_ui_while_queued(monkeypatch):
    """本地通道排满时提交卸载：排队期间 UI 不动，任务真正开始才卸载"""
    import ui.controller as controller_mod
    from ui.installer import PluginInstaller

    ctl = _new_ctl(monkeypatch)
    meta = {"name": "demo", "version": "1.0.0", "description": "x"}
    ctl._all_plugins = [meta]

    evts = [threading.Event() for _ in range(controller_mod._MAX_CONCURRENT_LOCAL_TASKS)]
    for i, evt in enumerate(evts):
        _submit_blocking(ctl, "disable", f"d{i}", evt)

    order = []
    monkeypatch.setattr(PluginInstaller, "uninstall", lambda self, n: order.append("uninstall") or True)
    import ui.installer as installer_mod

    monkeypatch.setattr(
        installer_mod, "plugin_control",
        lambda: {"unload_ui": lambda name, timeout=10.0: order.append("unload_ui") or True},
    )

    res = ctl.uninstall("demo")
    assert res["ok"]
    payload = ctl._plugin_payload(meta)
    assert payload["busy"] and payload["queued"], "卸载应在队列里排队"
    assert order == [], "排队期间不得拆 UI，也不得删除目录"

    for evt in evts:
        evt.set()
    assert _wait_until(lambda: "uninstall" in order), f"排队卸载未启动: {order}"
    assert order == ["unload_ui", "uninstall"], f"应先卸 UI 再删目录: {order}"
    assert _wait_until(lambda: not ctl._task_active), "任务未全部结束"
    ctl._cleanup_worker()
