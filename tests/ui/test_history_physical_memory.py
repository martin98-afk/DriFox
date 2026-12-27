"""离屏长会话切换的物理占用。单独运行，避免其他界面用例遗留窗口。"""

import os
import sys
import time

import psutil
import pytest
from PyQt5.QtWidgets import QApplication

from plugins.foundation.utils._startup_probe import footprint_mb
from plugins.qt_frontend.widgets.servo_view import ServoView, servo_host_path
from plugins.qt_frontend.widgets.webview_pool import WebViewPool
from tests.ui.test_history_first_paint import _make_messages, _reset_to_empty_session, _seed_history

pytestmark = [
    pytest.mark.ui,
    pytest.mark.perf_long,
    pytest.mark.skipif(sys.platform != "darwin" or servo_host_path() is None, reason="需要 macOS 和 Servo 宿主"),
    pytest.mark.skipif(os.environ.get("DRIFOX_MEMORY_SOAK") != "1", reason="按需运行物理内存长测"),
]


def _snapshot(stage, started):
    # 连同已失去视图、尚未退出的宿主一起统计，避免漏掉关页后的物理占用。
    hosts = []
    for process in psutil.Process().children(recursive=True):
        try:
            if "servo" in process.name().lower():
                hosts.append(footprint_mb(process.pid))
        except psutil.NoSuchProcess:
            continue
    qt = footprint_mb()
    servo = sum(hosts)
    views = [w for w in QApplication.allWidgets() if isinstance(w, ServoView)]
    print(
        f"[footprint] {stage} t={time.monotonic() - started:.1f}s qt={qt:.1f} "
        f"servo={servo:.1f} total={qt + servo:.1f} MiB hosts={len(hosts)} views={len(views)} "
        f"pool={WebViewPool.get_instance().size()}",
        flush=True,
    )
    assert qt > 0
    return servo, views


def test_history_switch_physical_memory(ui_app, qtbot):
    chat = ui_app["chat_window"]
    started = time.monotonic()
    qtbot.wait(4200)
    _snapshot("empty", started)
    sessions = []
    for i in range(8):
        messages = _make_messages(12, True)
        for message in messages:
            message["content"] += f" - {i}"
        sessions.append(_seed_history(chat, messages, f"physical-{i}"))

    rounds = int(os.environ.get("DRIFOX_MEMORY_SOAK_ROUNDS", "48"))
    assert rounds >= len(sessions)
    for step in range(rounds):
        sid = sessions[step % len(sessions)]
        chat._load_session_from_record(chat.history_manager.get_session_by_session_id(sid))
        qtbot.wait(1750)
        assert chat._displayed_session_id == sid
        if (step + 1) % 8 == 0:
            servo, views = _snapshot(f"switch-{step + 1}", started)
            assert servo > 0
            assert any(view.isVisible() and not view._image.isNull() for view in views)
    qtbot.wait(6700)
    _snapshot("settled", started)
    _reset_to_empty_session(chat)
    for delay, label in ((500, "return"), (7600, "return+8s"), (10000, "return+18s"), (15000, "return+33s")):
        qtbot.wait(delay)
        _snapshot(label, started)
    assert WebViewPool.get_instance().size() == 0
