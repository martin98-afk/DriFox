"""Windows 真窗口滚动回放。设置 DRIFOX_SCROLL_CAPTURE=1 并显式运行本文件。

可用 DRIFOX_UI_RENDER_BACKEND=hardware / software 选择隔离进程的渲染配置。
"""

import os
import sys
import threading
import time
import zlib

import pytest
from PyQt5.QtCore import QEvent, QEventLoop, QObject, QPoint, QPointF, Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication

pytestmark = [
    pytest.mark.perf,
    pytest.mark.skipif(
        sys.platform != "win32" or os.environ.get("QT_QPA_PLATFORM") == "offscreen",
        reason="Windows 原生合成采样无法在离屏 Qt 平台上运行",
    ),
]


class _ScrollInput(QObject):
    tick = pyqtSignal(float, int)


def _percentiles(samples):
    ordered = sorted(samples)
    return [round(ordered[round(q * (len(ordered) - 1))], 2) for q in (0.5, 0.95, 0.99, 1.0)]


@pytest.mark.parametrize(
    ("gesture", "rounds"),
    [
        pytest.param("wheel", 80, id="wheel"),
        pytest.param("thumb", 600, id="thumb"),
        pytest.param("thumb", 6000, id="thumb-6000"),
    ],
)
def test_history_scroll_frame_pacing(ui_app, qtbot, gesture, rounds):
    screen = QApplication.primaryScreen()
    if screen is None or QApplication.platformName() != "windows":
        pytest.skip("窗口合成采样需要 Windows 原生 Qt 平台")
    capture_module = pytest.importorskip("windows_capture")
    window = ui_app["tm"]
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    manager = chat.session_manager
    session = manager.create_new_session()
    for i in range(rounds):
        session.messages.extend(
            [
                {"role": "user", "content": f"Question {i}: explain section {i}."},
                {
                    "role": "assistant",
                    "content": f"## Section {i}\n\n"
                    + "Continuous scrolling / 渲染、布局与滚动距离。 " * 18
                    + f"\n\n- Entry {i}\n- End",
                },
            ]
        )
    manager.set_current_session(session)
    chat._display_current_session()
    old_geometry = window.saveGeometry()
    try:
        window.showNormal()
        window.resize(1180, 760)
        window.move(screen.availableGeometry().topLeft())
        window.raise_()
        qtbot.waitUntil(lambda: not chat._loading_session and not chat._pending_lazy_cards, timeout=30000)
        qtbot.wait(3000)
        print(f"回放历史 {rounds} 轮")
        _capture_scroll(window, chat, capture_module.WindowsCapture, qtbot, gesture)
    finally:
        window.restoreGeometry(old_geometry)


def _capture_scroll(window, chat, capture_type, qtbot, gesture):
    viewport = chat.chat_scroll_area.viewport()
    center = QPointF(viewport.rect().center())
    global_center = QPointF(viewport.mapToGlobal(center.toPoint()))
    corner = viewport.mapTo(window, QPoint())
    # 只取本测试窗口正文内部，归一化坐标适配实际捕获像素的 DPI。
    left = (corner.x() + viewport.width() * 0.05) / window.width()
    right = (corner.x() + viewport.width() * 0.95) / window.width()
    top = (corner.y() + viewport.height() * 0.06) / window.height()
    bottom = (corner.y() + viewport.height() * 0.94) / window.height()
    frames = []
    capture = capture_type(window_hwnd=int(window.winId()), cursor_capture=False, minimum_update_interval=0)

    @capture.event
    def on_frame_arrived(frame, control):
        pixels = frame.frame_buffer[
            int(top * frame.height) : int(bottom * frame.height) : 8,
            int(left * frame.width) : int(right * frame.width) : 8,
            :3,
        ]
        frames.append((time.perf_counter(), frame.timespan, zlib.crc32(pixels.tobytes())))

    @capture.event
    def on_closed():
        pass

    source = _ScrollInput()
    latencies = []
    distance = 0
    bar = chat.chat_scroll_area.verticalScrollBar()

    # 在 GUI 线程连接槽，后台投递通过 Qt 的自动队列连接到达此线程。
    loop = QEventLoop()

    def wheel(index):
        delta = 25 if index < 470 or index > 720 else -25
        event = QWheelEvent(
            center,
            global_center,
            QPoint(0, delta),
            QPoint(),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.ScrollUpdate,
            False,
        )
        QApplication.sendEvent(viewport, event)

    from tests.ui.test_history_first_paint import _slider_event, _slider_rect

    if gesture == "thumb":
        assert bar.value() == bar.maximum() > 0
    handle = _slider_rect(bar)
    thumb_start = handle.center()
    thumb_travel = bar.height() - handle.height()

    def drag(index):
        if index == 0:
            _slider_event(bar, QEvent.MouseButtonPress, thumb_start, Qt.LeftButton, Qt.LeftButton)
        # 每 1.6 秒走完一趟，移动点均处于滑块可用行程内。
        progress = 1 - abs(1 - (index / 192) % 2)
        point = thumb_start - QPoint(0, round(thumb_travel * progress))
        _slider_event(bar, QEvent.MouseMove, point, Qt.NoButton, Qt.LeftButton)
        if index == 959:
            _slider_event(bar, QEvent.MouseButtonRelease, point, Qt.LeftButton, Qt.NoButton)

    send = drag if gesture == "thumb" else wheel

    def deliver(due, index):
        nonlocal distance
        if index == 0:
            assert QThread.currentThread() == viewport.thread()
        latencies.append((time.perf_counter() - due) * 1000)
        old = bar.value()
        send(index)
        distance += abs(bar.value() - old)
        if index == 959:
            loop.quit()

    source.tick.connect(deliver)
    stopped = threading.Event()
    controller = capture.start_free_threaded()
    start = time.perf_counter() + 0.8

    def replay():
        for index in range(960):
            due = start + index / 120
            time.sleep(max(0, due - time.perf_counter()))
            if stopped.is_set():
                return
            source.tick.emit(due, index)

    worker = threading.Thread(target=replay)
    # 用真实事件循环等待输入，避免测试框架的轮询间隔进入帧时间。
    timeout = QTimer()
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)
    try:
        worker.start()
        timeout.start(30000)
        loop.exec_()
        qtbot.wait(400)
    finally:
        timeout.stop()
        stopped.set()
        if worker.ident is not None:
            worker.join()
        controller.stop()

    assert len(latencies) == 960 and distance > 0
    if gesture == "thumb":
        assert distance > 4 * bar.maximum() and not bar.isSliderDown()
    samples = [(stamp, checksum) for received, stamp, checksum in frames if start + 0.1 < received < start + 7.95]
    changed = [stamp for i, (stamp, checksum) in enumerate(samples) if i == 0 or checksum != samples[i - 1][1]]
    assert len(changed) >= 2, "未采到正文画面的连续变化"
    intervals = [(b - a) / 10000 for a, b in zip(changed, changed[1:])]
    from plugins.qt_frontend.utils.render_env import describe_applied

    print(
        f"{gesture} 渲染后端 {describe_applied()['backend']}，输入排队 ms (p50/p95/p99/max) {_percentiles(latencies)}，位移 {distance} px"
    )
    print(
        f"合成帧间隔 ms {_percentiles(intervals)}, >33.4 ms {sum(ms > 33.4 for ms in intervals)}, "
        f"正文变化帧 {len(changed)}/{len(samples)}"
    )
