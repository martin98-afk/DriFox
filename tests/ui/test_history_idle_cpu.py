"""离屏 WebView 窗口的静置 CPU 采样。单独运行，避免前置用例残留页面。"""

import os
from time import perf_counter

import psutil
import pytest
from PyQt5.QtCore import QEventLoop, QTimer

from tests.ui.test_history_first_paint import _make_messages, _reset_to_empty_session, _seed_history


def _wait_idle(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec_()


def _cpu_snapshot():
    main = psutil.Process()
    times = {}
    for proc in [main, *main.children(recursive=True)]:
        try:
            name = proc.name()
            if proc.pid != main.pid and "webengine" not in name.lower():
                continue
            cpu = proc.cpu_times()
            times[(proc.pid, proc.create_time(), name)] = cpu.user + cpu.system
        except psutil.NoSuchProcess:
            continue
    return times


def _sample(window, stage):
    before = _cpu_snapshot()
    start = perf_counter()
    _wait_idle(6500)
    elapsed = perf_counter() - start
    after = _cpu_snapshot()
    for key in sorted(before.keys() | after.keys()):
        pid, _, name = key
        if key in before and key in after:
            usage = (after[key] - before[key]) * 100 / elapsed
            result = f"{usage:.2f}%"
        else:
            result = "期间启动" if key in after else "期间退出"
        print(f"[idle-cpu] {stage} elapsed={elapsed:.2f}s {name} pid={pid} {result}")
    intervals = sorted(timer.interval() for timer in window.findChildren(QTimer) if timer.isActive())
    print(f"[idle-cpu] {stage} 窗口对象树活动 QTimer 周期(ms)={intervals}")


@pytest.mark.perf
@pytest.mark.skipif(os.environ.get("DRIFOX_HISTORY_IDLE_CPU") != "1", reason="按需运行离屏静置 CPU 基准")
def test_long_history_idle_cpu(ui_app, qtbot):
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    chat = ui_app["chat_window"]
    window = ui_app["tm"]
    geometry = window.saveGeometry()
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    try:
        window.showNormal()
        window.resize(1120, 760)
        _reset_to_empty_session(chat)
        messages = _make_messages(600, True)
        for reply in messages[1::2]:
            reply["content"] += "\n\n**格式化正文**\n\n`函数()`"
        sid = _seed_history(chat, messages, "idle-cpu")
        chat.history_manager.peek_session_record(sid).pop("messages")
        assert chat.history_manager.peek_session_messages(sid) is None
        _wait_idle(3500)
        _sample(window, "空会话")
        chat._load_session_from_record({"session_id": sid})

        def latest_reply_ready():
            if (
                chat._displayed_session_id != sid
                or chat._loading_session
                or chat._history_first_paint_gate().is_waiting
                or not chat._batch_cards
            ):
                return False
            last_batch = chat._batch_cards[-1]
            if not last_batch:
                return False
            card = last_batch[0]
            return (
                isinstance(card.viewer, CodeWebViewer) and card.viewer._is_js_ready and card.is_layout_height_settled()
            )

        qtbot.waitUntil(latest_reply_ready, timeout=10000)
        _wait_idle(3500)
        _sample(window, "历史静置1")
        _sample(window, "历史静置2")
        assert latest_reply_ready()
    finally:
        _reset_to_empty_session(chat)
        window.restoreGeometry(geometry)
