# -*- coding: utf-8 -*-
"""system-cleaner 扫描线程生命周期回归测试

锁定的修复（2026-09）：
1. 关闭和重扫走协作式取消，主线程不等待磁盘操作，线程退出时才释放引用。
2. 被 cancel 的 worker 不发 finished：worker 销毁挂 t.finished，
   且引用在线程结束前不可丢——否则 GC 跨线程析构 QObject（0xC0000005）。
3. _walk_dir_size 改 scandir 实现，结果须与文件实际大小一致。
4. _async_scan(force=True) 扫描中途强制重扫；默认去抖跳过。
"""

import os
import sys
import types
import importlib.util

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QEventLoop, QTimer  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
UI_DIR = os.path.join(REPO_ROOT, "plugins", "system-cleaner", "ui")

PKG = "systemcleaner_test_pkg"


def _load_mods():
    """以临时包方式加载插件三模块（cards.py 用相对导入）"""
    if PKG in sys.modules:
        return (sys.modules[f"{PKG}.scanner"], sys.modules[f"{PKG}.cleaner"], sys.modules[f"{PKG}.cards"])
    pkg = types.ModuleType(PKG)
    pkg.__path__ = [UI_DIR]
    sys.modules[PKG] = pkg
    mods = {}
    for m in ("scanner", "cleaner", "cards"):
        full = f"{PKG}.{m}"
        spec = importlib.util.spec_from_file_location(full, os.path.join(UI_DIR, f"{m}.py"))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[full] = mod
        spec.loader.exec_module(mod)
        mods[m] = mod
    return mods["scanner"], mods["cleaner"], mods["cards"]


def _drain_events(ms: int):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec_()


# ── scanner 层 ──


def test_walk_dir_size_matches_files(tmp_path, qapp):
    """scandir 实现：目录总大小 = 全部文件字节和（含嵌套子目录）"""
    scanner, _cleaner, _cards = _load_mods()
    (tmp_path / "a.txt").write_bytes(b"x" * 100)
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "b.bin").write_bytes(b"y" * 1000)
    (sub / "nested").mkdir()
    (sub / "nested" / "c.log").write_bytes(b"z" * 10)
    assert scanner._walk_dir_size(tmp_path) == 1110


def test_walk_dir_size_empty_or_missing(tmp_path, qapp):
    scanner, _cleaner, _cards = _load_mods()
    assert scanner._walk_dir_size(tmp_path / "nope") == 0
    assert scanner._walk_dir_size(tmp_path) == 0


def test_scan_worker_cancel_no_finished(qapp):
    """cancel 后 run() 在目录边界返回，不发 finished（防孤儿回调）"""
    scanner, _cleaner, _cards = _load_mods()
    w = scanner._ScanWorker(scanner._drifox_dir())
    emitted = []
    w.finished.connect(emitted.append)
    w.cancel()
    w.run()
    assert emitted == []


def test_scan_worker_run_emits_sizes(qapp, tmp_path, monkeypatch):
    """正常完成：finished 携带全部 CACHE_DEFS 的 cid"""
    scanner, _cleaner, _cards = _load_mods()
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "a.log").write_bytes(b"q" * 7)
    monkeypatch.setattr(scanner, "CACHE_DEFS", scanner.CACHE_DEFS[:1])  # 仅 backups → 改指 logs
    monkeypatch.setattr(
        scanner,
        "CACHE_DEFS",
        [scanner.CleanerItem("logs", "📝", "日志文件", "logs", False)],
    )
    w = scanner._ScanWorker(tmp_path)
    result = []
    w.finished.connect(result.append)
    w.run()
    assert result == [{"logs": 7}]


# ── cards 层：线程生命周期 ──


@pytest.mark.parametrize("cleaning", [False, True])
def test_close_does_not_wait_for_busy_worker(qtbot, tmp_path, monkeypatch, cleaning):
    """关闭不能卡在磁盘操作上，取消扫描但不打断已经确认的清理。"""
    from threading import Event

    _, _, cards = _load_mods()
    started, release, done = Event(), Event(), Event()

    def blocked(worker):
        started.set()
        release.wait(2)
        done.set()
        if not getattr(worker, "_cancelled", False):
            worker.finished.emit({})

    monkeypatch.setattr(cards, "_drifox_dir", lambda: tmp_path)
    monkeypatch.setattr(cards._CleanWorker if cleaning else cards._ScanWorker, "run", blocked)
    card = cards.SystemCleanerCard()
    qtbot.addWidget(card)
    card.show()
    if cleaning:
        card._scanned_root = tmp_path
        card._start_cache_clean([], 0)
    else:
        card._async_scan()
    try:
        assert started.wait(1)
        thread, worker = next(iter(cards._jobs.items()))
        card._on_close()
        assert card.isHidden() and not done.is_set()
        assert not card._spinner._timer.isActive()
        assert cards._jobs[thread] is worker
        if cleaning:
            card.show_card()
            assert card._is_cleaning and not card._is_scanning
            card.hide()
        else:
            assert worker._cancelled and not card._is_scanning
    finally:
        release.set()
        qtbot.waitUntil(lambda: not cards._jobs)
    assert done.is_set() and not card._is_cleaning and not card._is_scanning
    card.show_card()
    qtbot.waitUntil(lambda: not card._is_scanning and not cards._jobs)
    assert card._refresh_btn.isEnabled()


def test_superseded_scan_cannot_publish_queued_result(qtbot, tmp_path, monkeypatch):
    from threading import Event

    _, _, cards = _load_mods()
    sent = Event()

    def scan(worker):
        worker.finished.emit({"logs": 99 if sent.is_set() else 111})
        sent.set()

    monkeypatch.setattr(cards, "_drifox_dir", lambda: tmp_path)
    monkeypatch.setattr(cards._ScanWorker, "run", scan)
    card = cards.SystemCleanerCard()
    qtbot.addWidget(card)
    updates = []
    monkeypatch.setattr(card._cache_rows["logs"], "set_size", updates.append)
    card._async_scan()
    assert sent.wait(1)
    card._async_scan(force=True)
    qtbot.waitUntil(lambda: not cards._jobs)
    assert updates == [99]


def test_cleanup_scan_keeps_worker_until_thread_finished(qtbot):
    """取消时从卡片摘除，线程完成后再清除保活引用。"""
    _scanner, _cleaner, cards = _load_mods()
    card = cards.SystemCleanerCard()
    try:
        card.show_card()  # 启动后台扫描
        thread = card._scan_thread
        assert thread is not None and cards._jobs[thread] is card._scan_worker
        card._cleanup_scan()
        assert card._scan_thread is None
        assert card._scan_worker is None
        qtbot.waitUntil(lambda: thread not in cards._jobs)
    finally:
        card.deleteLater()


def test_async_scan_force_restarts(qtbot, tmp_path, monkeypatch):
    """扫描中途 force 重扫：旧线程被取消（不发结果）、新线程启动"""
    scanner, _cleaner, cards = _load_mods()
    monkeypatch.setattr(cards, "_drifox_dir", lambda: tmp_path)
    (tmp_path / "cache").mkdir(parents=True, exist_ok=True)
    card = cards.SystemCleanerCard()
    try:
        card._async_scan()
        t1 = card._scan_thread
        assert t1 is not None
        assert card._is_scanning
        card._async_scan(force=True)
        t2 = card._scan_thread
        assert t2 is not None and t2 is not t1
        # 收尾：等全部线程退出，避免测试进程带线程析构
        card._cleanup_scan()
        qtbot.waitUntil(lambda: not cards._jobs)
    finally:
        card.deleteLater()


def test_async_scan_debounce_skips(qtbot, tmp_path, monkeypatch):
    """默认去抖：扫描中再次调用不启动新线程"""
    scanner, _cleaner, cards = _load_mods()
    monkeypatch.setattr(cards, "_drifox_dir", lambda: tmp_path)
    (tmp_path / "cache").mkdir(parents=True, exist_ok=True)
    card = cards.SystemCleanerCard()
    try:
        card._async_scan()
        t1 = card._scan_thread
        card._async_scan()
        assert card._scan_thread is t1
        card._cleanup_scan()
        qtbot.waitUntil(lambda: not cards._jobs)
    finally:
        card.deleteLater()


def test_memory_release_finishes_on_main_thread(qapp, monkeypatch):
    """内存释放收尾必须回到主线程（2026-11-01 修复锁定）

    b47875df 回归：拍3 换后台线程后用 QTimer.singleShot(0, ...) 回主线程，
    但 daemon 线程没有 Qt 事件循环，回调永不触发 → 按钮永久卡「释放中…」。
    修复后跨线程回主线程必须走信号（auto queued connection）。
    """
    _scanner, _cleaner, cards = _load_mods()
    monkeypatch.setattr(cards, "_release_memory_light", lambda: None)
    monkeypatch.setattr(cards, "_release_memory_deep_core", lambda: 3)
    from plugins.qt_frontend.widgets.webview_pool import WebViewPool
    released = []
    monkeypatch.setattr(WebViewPool.get_instance(), "clear", lambda: released.append(True))
    monkeypatch.setattr(cards, "_get_process_memory", lambda: 100)
    card = cards.SystemCleanerCard()
    try:
        card._on_memory_release()
        assert card._is_releasing_mem  # 触发后即处于释放中
        # 覆盖拍2 延迟 120ms + 后台线程 + queued 信号回投
        _drain_events(1500)
        assert released == [True]
        assert not card._is_releasing_mem  # 收尾必须发生
        assert card._mem_release_btn.isEnabled()
        assert card._mem_release_btn.text() != "释放中…"
    finally:
        card.deleteLater()
