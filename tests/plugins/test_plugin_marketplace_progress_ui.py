# -*- coding: utf-8 -*-
"""插件市场「进度 + 取消」的控制器层回归测试

覆盖：
1. 安装/更新提交后插件 payload 标记 busy + cancellable + busy_text
2. 进度回调写入任务并推 progress 事件（fraction/None + 文案），payload 反映 progress
3. 取消运行中任务的 token 置位、任务转「取消中…」；排队中任务直接出队
4. 取消完成后任务退出活跃表、不写失败记录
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


def _new_ctl():
    from ui.controller import MarketplaceController

    ctl = MarketplaceController()
    ctl._record_task_result = lambda *a, **k: None
    return ctl


def _meta(name="demo"):
    return {"name": name, "version": "1.0.0", "description": "x"}


def test_install_button_shows_cancel(monkeypatch):
    """提交安装后 payload 标记可取消（前端按钮显示「取消」）且任务处于 busy"""
    from ui.installer import PluginInstaller

    evt = threading.Event()
    monkeypatch.setattr(PluginInstaller, "install_with_dependencies", lambda self, m: (evt.wait(5), True)[1])

    ctl = _new_ctl()
    ctl._async_install(_meta("demo"))
    _pump(0.05)

    task = ctl._active_tasks.get("demo")
    assert task is not None, "任务未进入活跃表"
    assert ctl._is_cancellable(task), "安装阶段应标记为可取消"

    payload = ctl._plugin_payload(_meta("demo"))
    assert payload["busy"], "提交后应处于 busy"
    assert payload["cancellable"], "安装/更新阶段 payload 应可取消"
    assert payload["busy_text"] == "安装中…", f"busy_text 不符: {payload['busy_text']!r}"

    evt.set()
    assert _wait_until(lambda: not ctl._task_active), "任务未结束"
    ctl._cleanup_worker()


def test_progress_updates_bar():
    """进度回调：确定进度设数值，None 表示不确定进度，并推 progress 事件"""
    ctl = _new_ctl()
    task = {
        "kind": "install",
        "name": "demo",
        "busy_text": "安装中…",
        "progress": None,
        "progress_text": "",
        "token": None,
        "cancellable": True,
    }
    ctl._active_tasks["demo"] = task
    seen = []
    ctl.progress.connect(lambda payload: seen.append(payload))

    ctl._on_task_progress(task, 0.42, "下载中 42%")
    _pump(0.05)
    assert task["progress"] == 0.42
    assert task["progress_text"] == "下载中 42%"
    assert seen and seen[-1]["name"] == "demo"
    assert seen[-1]["progress"] == 0.42
    assert seen[-1]["progress_text"] == "下载中 42%"

    payload = ctl._plugin_payload(_meta("demo"))
    assert payload["progress"] == 0.42
    assert payload["busy_text"] in ("安装中…", "下载中 42%")

    ctl._on_task_progress(task, None, "解压中")
    _pump(0.05)
    assert task["progress"] is None, "None 应记录为不确定进度"
    assert task["progress_text"] == "解压中"
    assert seen[-1]["progress"] is None

    ctl._active_tasks.pop("demo", None)


def test_cancel_running_task_sets_token(monkeypatch):
    """取消运行中任务：token 被置位，文案转「取消中…」且不可再取消"""
    from ui.installer import PluginInstaller

    evt = threading.Event()
    monkeypatch.setattr(PluginInstaller, "install_with_dependencies", lambda self, m: (evt.wait(5), True)[1])

    ctl = _new_ctl()
    ctl._async_install(_meta("demo"))
    _pump(0.05)
    task = ctl._active_tasks.get("demo")
    assert task is not None, "任务未进入活跃表"

    ctl._cancel_task("demo")
    _pump(0.02)

    assert task["token"].cancelled, "取消必须置位 token"
    assert task["busy_text"] == "取消中…", f"应转「取消中…」，实际 {task['busy_text']!r}"
    assert not ctl._is_cancellable(task), "取消中不应再提供取消入口"

    evt.set()
    _wait_until(lambda: not ctl._task_active)
    ctl._cleanup_worker()


def test_cancel_queued_task_removes_it(monkeypatch):
    """排队中的任务取消：直接出队并解除 busy（无需等 worker）"""
    import ui.controller as controller_mod
    from ui.installer import PluginInstaller

    evt = threading.Event()
    monkeypatch.setattr(PluginInstaller, "install_with_dependencies", lambda self, m: (evt.wait(5), True)[1])
    monkeypatch.setattr(controller_mod, "_MAX_CONCURRENT_TASKS", 1)

    ctl = _new_ctl()
    ctl._async_install(_meta("a"))
    ctl._async_install(_meta("b"))
    _pump(0.05)

    assert any(t["name"] == "b" for t in ctl._task_queue), "b 应排队"
    ctl._cancel_task("b")
    _pump(0.02)

    assert not any(t["name"] == "b" for t in ctl._task_queue), "排队任务必须出队"
    assert ctl._task_for("b") is None, "取消排队任务后应退出 busy"

    evt.set()
    _wait_until(lambda: not ctl._task_active)
    ctl._cleanup_worker()


def test_cancelled_task_not_recorded_as_failure(monkeypatch):
    """用户取消不得写进「下载/更新记录」的失败条目，且任务退出活跃表"""
    from ui.cancel import CancelToken
    from ui.controller import _CANCELLED_MARK

    ctl = _new_ctl()
    recorded = []
    monkeypatch.setattr(ctl, "_record_task_result", lambda t, ok, err="": recorded.append((ok, err)))

    task = {
        "kind": "install",
        "name": "demo",
        "meta": _meta("demo"),
        "token": CancelToken(),
        "busy_text": "安装中…",
    }
    ctl._active_tasks["demo"] = task
    ctl._task_active = True

    ctl._on_task_error(task, f"{_CANCELLED_MARK}已取消")
    _pump(0.02)

    assert recorded == [], "取消不是失败，不得写失败记录"
    assert "demo" not in ctl._active_tasks, "取消完成后任务应退出活跃表"
    assert ctl._task_for("demo") is None, "取消完成后不应再 busy"


def test_cancel_task_refused_after_seal():
    """封盘后（落位/装依赖）取消不得生效，也不能把 UI 切成「取消中…」"""
    from ui.cancel import CancelToken

    ctl = _new_ctl()
    toasts = []
    ctl.toast.connect(lambda payload: toasts.append(payload))

    token = CancelToken()
    token.seal()
    task = {
        "kind": "install",
        "name": "demo",
        "meta": _meta("demo"),
        "token": token,
        "busy_text": "安装依赖",
        "cancellable": True,
    }
    ctl._active_tasks["demo"] = task
    ctl._task_active = True

    ok = ctl._cancel_task("demo")
    _pump(0.02)

    assert ok is False, "封盘后取消应返回 False"
    assert task["busy_text"] == "安装依赖", f"不得切「取消中…」，实际 {task['busy_text']!r}"
    assert token.cancelled is False, "封盘后 token 不得被置取消"
    assert toasts and "无法取消" in toasts[-1]["text"], f"应提示无法取消，实际 {toasts!r}"

