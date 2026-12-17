# -*- coding: utf-8 -*-
"""回归测试：重渲染后任务行的「下载中」状态不得丢失

背景：旧 Qt 版行控件在重建时会丢 _busy；新实现（MarketplaceController）
把任务状态放在控制器（_task_queue 排队 + _active_tasks 运行中），
`_plugin_payload` 每次从任务表派生 busy / busy_text / cancellable / progress。
行/卡片由快照重建也能恢复 busy，已完成任务不会误恢复。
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
    deadline = time.time() + timeout
    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    while time.time() < deadline:
        if app is not None:
            app.processEvents()
        if pred():
            return True
        time.sleep(interval)
    return False


def _pump(seconds=0.2):
    app = __import__("PyQt5.QtWidgets", fromlist=["QApplication"]).QApplication.instance()
    deadline = time.time() + seconds
    while time.time() < deadline:
        if app is not None:
            app.processEvents()
        time.sleep(0.01)


def _make_plugins(n, market="m"):
    return [
        {
            "name": f"plugin-{market}-{i:03d}",
            "version": "1.2.3",
            "description": "这是一个非常长的插件描述文本用于测试换行行为，" + "额外填充内容" * 6,
            "categories": ["工具"],
        }
        for i in range(n)
    ]


def test_restore_only_active_and_queued():
    """快照只恢复运行中/排队中任务的 busy，已完成任务不恢复"""
    from ui.controller import MarketplaceController

    ctl = MarketplaceController()
    # p0 运行中，p1/p2 排队中，p3 已完成（不在任何列表）
    ctl._active_tasks["p0"] = {
        "kind": "install",
        "name": "p0",
        "busy_text": "下载中…",
        "status_text": "下载中…",
        "status_color": "gray",
        "progress": None,
        "progress_text": "",
        "token": None,
        "cancellable": False,
    }
    ctl._task_queue = [
        {
            "kind": "install",
            "name": "p1",
            "busy_text": "安装中…",
            "status_text": "安装中…",
            "status_color": "gray",
            "progress": None,
            "progress_text": "",
            "token": None,
            "cancellable": False,
        },
        {
            "kind": "update",
            "name": "p2",
            "busy_text": "更新中…",
            "status_text": "更新中…",
            "status_color": "gray",
            "progress": None,
            "progress_text": "",
            "token": None,
            "cancellable": False,
        },
    ]

    p0 = ctl._plugin_payload({"name": "p0", "version": "1.0.0"})
    p1 = ctl._plugin_payload({"name": "p1", "version": "1.0.0"})
    p2 = ctl._plugin_payload({"name": "p2", "version": "1.0.0"})
    p3 = ctl._plugin_payload({"name": "p3", "version": "1.0.0"})

    assert p0["busy"] and p0["busy_text"] == "下载中…", "运行中任务未恢复 busy"
    assert p1["busy"] and p1["busy_text"] == "安装中…", "排队任务未恢复 busy"
    assert p2["busy"] and p2["busy_text"] == "更新中…", "排队任务未恢复 busy"
    assert not p3["busy"], "已完成任务被误恢复 busy"

    ctl._cleanup_worker()


def test_restore_after_late_row_creation():
    """任务在数据重建后才出现：快照按任务表实时派生 busy（不依赖行对象）"""
    from ui.controller import MarketplaceController

    ctl = MarketplaceController()
    ctl._active_tasks["p-late"] = {
        "kind": "install",
        "name": "p-late",
        "busy_text": "下载中…",
        "status_text": "下载中…",
        "status_color": "gray",
        "progress": None,
        "progress_text": "",
        "token": None,
        "cancellable": False,
    }

    assert ctl._plugin_payload({"name": "p-late"})["busy"] is True

    # 缺 name 的任务：跳过不抛异常
    ctl._task_queue.append({"kind": "install", "name": "", "busy_text": "安装中…"})
    snap_ok = ctl._plugin_payload({"name": "other"})
    assert snap_ok["busy"] is False

    ctl._cleanup_worker()


def test_rebuild_preserves_task_busy(monkeypatch):
    """真实渲染路径：提交任务后全量重建 → 下载中状态保持；完成后解除"""
    import ui.controller as controller_mod
    from ui.controller import MarketplaceController
    from ui.installer import PluginInstaller
    from ui.marketplace_manager import MarketplaceSourceManager

    class _DummyRecords:
        def add(self, *a, **k):
            pass

        def get(self, limit=50):
            return []

    monkeypatch.setattr(controller_mod, "get_records", lambda: _DummyRecords())

    monkeypatch.setattr(
        MarketplaceSourceManager,
        "get_sources",
        lambda self: [{"name": "fake", "source": {"source": "url", "url": "x"}}],
    )
    monkeypatch.setattr(
        MarketplaceSourceManager,
        "fetch_marketplace",
        lambda self, src, force=False: {"name": "fake", "plugins": _make_plugins(30)},
    )
    monkeypatch.setattr(PluginInstaller, "install", lambda self, meta: True)
    monkeypatch.setattr(PluginInstaller, "get_installed_map", lambda self, use_cache=True: {})
    monkeypatch.setattr(PluginInstaller, "get_status_map", lambda self, use_cache=True: {})

    ctl = MarketplaceController()
    ctl.show()

    assert _wait_until(lambda: bool(ctl._all_plugins)), "首屏数据未到达"
    _pump(0.3)

    name = ctl._all_plugins[0]["name"]
    import threading

    task_done_evt = threading.Event()
    ctl._submit_task(
        kind="install",
        name=name,
        fn=lambda: (task_done_evt.wait(5), True)[1],
        busy_text="下载中…",
        status_text="下载中…",
        status_color="gray",
    )
    assert ctl._task_for(name) is not None, "提交任务后应处于 busy"

    # 模拟切 tab 回来：全量重建列表（快照重新计算）
    ctl._render_plugins(list(ctl._all_plugins))
    _pump(0.3)

    payload = ctl._plugin_payload(ctl._all_plugins[0])
    assert payload["busy"], "重建后「下载中」状态被刷新没（bug 回归）"
    assert payload["busy_text"] == "下载中…", "重建后 busy 文案丢失"

    # 放行任务完成 → busy 解除（不误恢复）
    task_done_evt.set()
    assert _wait_until(lambda: not ctl._task_active), "任务未完成"
    _pump(0.3)
    payload = ctl._plugin_payload(ctl._all_plugins[0])
    assert not payload["busy"], "任务完成后仍 busy（误恢复）"

    ctl._cleanup_worker()
