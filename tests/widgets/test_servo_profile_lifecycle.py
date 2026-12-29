# -*- coding: utf-8 -*-
"""Servo 临时 profile 生命周期：共享视图不再建 view-*，孤儿目录按启动清扫。"""

import os
import time
from pathlib import Path

import pytest

from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets import servo_view as sv


def _age(path: Path, seconds: float) -> None:
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp))


def _sweep_and_wait():
    worker = sv._sweep_stale_profiles_once()
    if worker is not None:
        worker.join(timeout=3)
        assert not worker.is_alive()


def _isolate(monkeypatch, root: Path, *, host_running=False):
    # Windows 下 Servo 宿主以低完整性运行，tmp_path 默认是 Medium 目录，需补标签才能写。
    sv._ensure_low_integrity_dir(root)
    monkeypatch.setattr(sv, "_profile_root", lambda: root)
    monkeypatch.setattr(sv, "_servo_host_running", lambda: host_running)
    monkeypatch.setattr(sv, "_profiles_swept", False)
    monkeypatch.delenv("DRIFOX_SERVO_SWEEP", raising=False)


def test_shared_view_reuses_host_profile_without_view_dir(qapp, monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    owner = QWidget()
    view = sv.ServoView(owner, transparent=True, chat_owner=owner)
    try:
        assert not list(tmp_path.glob("view-*"))
        chats = list(tmp_path.glob("chat-*"))
        assert len(chats) == 1
        assert Path(view._profile.path()) == chats[0]
        # 共享宿主目录归进程所有，视图侧 remove() 不得删它。
        view._profile.remove()
        assert chats[0].is_dir()
    finally:
        view.deleteLater()
        owner.deleteLater()


def test_standalone_view_keeps_own_profile_dir(qtbot, qapp, monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    view = sv.ServoView()
    qtbot.addWidget(view)
    profile = Path(view._profile.path())
    assert profile.parent == tmp_path
    assert profile.name.startswith("view-")
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    qtbot.waitUntil(lambda: not profile.exists(), timeout=5000)


def test_sweep_removes_stale_view_and_chat_profiles_only(qapp, monkeypatch, tmp_path):
    for name, age in (("view-old", 7200), ("chat-old", 7200), ("view-fresh", 5), ("probe-old", 7200)):
        directory = tmp_path / name
        directory.mkdir()
        _age(directory, age)
    stray_file = tmp_path / "view-file"
    stray_file.write_text("x", encoding="utf-8")
    _age(stray_file, 7200)
    _isolate(monkeypatch, tmp_path)
    _sweep_and_wait()
    assert not (tmp_path / "view-old").exists()
    assert not (tmp_path / "chat-old").exists()
    assert (tmp_path / "view-fresh").is_dir()
    assert (tmp_path / "probe-old").is_dir()
    assert stray_file.is_file()


def test_deferred_sweep_keeps_original_root_and_cutoff(monkeypatch, tmp_path):
    """延后清理时保留首次调度的目录和过期边界，期间更新过的目录不能删除。"""
    _isolate(monkeypatch, tmp_path)
    old = tmp_path / "view-old"
    old.mkdir()
    _age(old, 7200)
    updated = tmp_path / "chat-updated"
    updated.mkdir()
    _age(updated, 7200)

    class DeferredTimer(sv.Timer):
        def start(self):
            pass  # 等模拟目录更新后再执行

    monkeypatch.setattr(sv, "Timer", DeferredTimer)
    worker = sv._sweep_stale_profiles_once()
    assert isinstance(worker, DeferredTimer) and worker.interval > 0
    assert old.is_dir() and updated.is_dir()
    monkeypatch.setattr(sv, "_profile_root", lambda: tmp_path / "another")
    os.utime(updated, None)
    worker.function(*worker.args, **worker.kwargs)
    assert not old.exists()
    assert updated.is_dir()


def test_sweep_runs_once_per_process(monkeypatch, tmp_path):
    old = tmp_path / "view-old"
    old.mkdir()
    _age(old, 7200)
    _isolate(monkeypatch, tmp_path)
    _sweep_and_wait()
    assert not old.exists()
    later = tmp_path / "view-later"
    later.mkdir()
    _age(later, 7200)
    _sweep_and_wait()
    assert later.is_dir()


def test_sweep_skips_when_servo_host_running(monkeypatch, tmp_path):
    old = tmp_path / "chat-old"
    old.mkdir()
    _age(old, 7200)
    _isolate(monkeypatch, tmp_path, host_running=True)
    _sweep_and_wait()
    assert old.is_dir()


def test_sweep_respects_env_off(monkeypatch, tmp_path):
    old = tmp_path / "view-old"
    old.mkdir()
    _age(old, 7200)
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setenv("DRIFOX_SERVO_SWEEP", "0")
    _sweep_and_wait()
    assert old.is_dir()


@pytest.mark.skipif(sv.servo_host_path() is None, reason="需要构建 drifox-servo-host")
def test_shared_view_dispose_leaves_no_view_profile(qtbot, qapp, monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    owner = QWidget()
    qtbot.addWidget(owner)
    view = sv.ServoView(owner, transparent=True, chat_owner=owner)
    chat = Path(view._profile.path())
    with qtbot.waitSignal(view.loadFinished, timeout=15000) as loaded:
        view.setHtml("<p>profile probe</p>")
    assert loaded.args == [True]
    assert list(chat.glob("document-*.html"))
    view.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    qtbot.waitUntil(lambda: not chat.exists(), timeout=8000)
    assert not list(tmp_path.glob("view-*"))


def test_fresh_profiles_avoid_process_enumeration(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    (tmp_path / "chat-new").mkdir()
    calls = []
    monkeypatch.setattr(sv, "_servo_host_running", lambda: calls.append(True))
    _sweep_and_wait()
    assert not calls


def test_profile_scan_runs_outside_ui_thread(monkeypatch, tmp_path):
    import threading

    _isolate(monkeypatch, tmp_path)
    old = tmp_path / "view-old"
    old.mkdir()
    _age(old, 7200)
    calls = []
    monkeypatch.setattr(sv, "_servo_host_running", lambda: calls.append(threading.current_thread()))
    _sweep_and_wait()
    assert len(calls) == 1 and calls[0] is not threading.current_thread()
    assert old.is_dir()  # 无法确认宿主状态时保守保留
