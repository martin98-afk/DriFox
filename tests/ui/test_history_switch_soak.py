"""反复打开长短会话、滚动后回到欢迎页，观察 Qt 与 Servo 的占用是否收敛。"""

import os
from time import monotonic

import psutil
import pytest
from PyQt5.QtWidgets import QApplication

from plugins.qt_frontend.capabilities.history_core import _session_manage
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.servo_view import ServoView, servo_host_path
from plugins.qt_frontend.widgets.webview_pool import WebViewPool
from tests.ui.test_history_first_paint import _make_messages, _reset_to_empty_session, _seed_history

pytestmark = [
    pytest.mark.ui,
    pytest.mark.perf_long,
    pytest.mark.skipif(servo_host_path() is None, reason="需要离屏 Servo 宿主"),
    pytest.mark.skipif(not os.environ.get("DRIFOX_HISTORY_SOAK_ROUNDS"), reason="按需运行切换压力测试"),
]


def _snapshot(stage, start):
    process = psutil.Process()
    children = []
    for child in process.children(recursive=True):
        try:
            if "servo" in child.name().lower():
                children.append(child.memory_info())
        except psutil.NoSuchProcess:
            continue
    info = process.memory_info()
    field = "private" if hasattr(info, "private") else "rss"
    qt = getattr(info, field) / 2**20
    servo = sum(getattr(item, field) for item in children) / 2**20
    count_handles = getattr(process, "num_handles", None) or getattr(process, "num_fds", None)
    handles = count_handles() if count_handles else -1
    widgets = QApplication.allWidgets()
    cards = sum(isinstance(w, MessageCard) for w in widgets)
    views = sum(isinstance(w, ServoView) for w in widgets)
    pool = WebViewPool.get_instance()
    print(
        f"[soak] {stage} t={monotonic() - start:.1f} {field}_MiB qt={qt:.1f} servo={servo:.1f} "
        f"hosts={len(children)} handles={handles} widgets={len(widgets)} "
        f"cards={cards} views={views} pool={pool.size() + pool.size(light=True)}",
        flush=True,
    )
    return cards, views


def test_history_switch_soak(ui_app, qtbot):
    assert QApplication.platformName() == "offscreen"
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    sessions = []
    for i, count in enumerate([8, 120, 32, 96, 24, 48, 64, 12]):
        sessions.append((_seed_history(chat, _make_messages(count, i % 2 == 1), f"soak-{i}"), count))
    request = _session_manage(chat)["request_select"]
    start = monotonic()
    _snapshot("initial", start)
    iterations = int(os.environ["DRIFOX_HISTORY_SOAK_ROUNDS"])
    assert iterations >= 16
    samples = []
    for step in range(iterations):
        sid, size = sessions[step % len(sessions)]
        assert request(sid)
        qtbot.waitUntil(lambda: chat._displayed_session_id == sid and not chat._loading_session_id, timeout=8000)
        assert len(chat._message_batch) == 2 * size
        qtbot.wait(180)
        bar = chat.chat_scroll_area.verticalScrollBar()
        chat._mark_user_scroll_input()
        bar.setValue(bar.maximum() * 2 // 3)
        qtbot.wait(150)
        assert chat._displayed_session_id == sid
        if size >= 32:
            assert bar.value() < bar.maximum()
        if (step + 1) % len(sessions) == 0:
            samples.append(_snapshot(str(step + 1), start))
    _reset_to_empty_session(chat)
    qtbot.wait(800)
    _snapshot("empty", start)
    qtbot.wait(8500)
    _snapshot("settled", start)
    # 绝对内存随渲染后端变化。同一批会话多次重开不能使卡片或渲染视图持续累加。
    assert samples[-1][0] <= samples[0][0] + 16
    assert samples[-1][1] <= samples[0][1] + 16
