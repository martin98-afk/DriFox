"""离屏整窗混合负载。记录滚动、缩放、逐键输入和同一时刻各进程的物理内存。"""

import ctypes
import json
import os
import sys
import threading
from collections import defaultdict
from time import perf_counter, thread_time

import psutil
import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtWidgets import QApplication

from benchmarks.bench_scene_fluency import _long_md
from plugins.foundation.utils._startup_probe import footprint_mb
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.ui.test_history_first_paint import _make_messages, _reset_to_empty_session, _seed_history
from tests.ui.test_scroll_stability import _wheel

pytestmark = [
    pytest.mark.ui,
    pytest.mark.perf_long,
    pytest.mark.skipif(os.getenv("DRIFOX_INTERACTION_LOAD") != "1", reason="显式运行整窗混合负载"),
]


class _LoadSampler:
    """独立采样，防止主线程阻塞时遗漏峰值。总量按同一轮读数相加。"""

    def __init__(self):
        self.pid = os.getpid()
        self._children = ctypes.CDLL("/usr/lib/libSystem.B.dylib").proc_listchildpids
        self._children.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
        self._children.restype = ctypes.c_int
        self._buffer = (ctypes.c_int * 256)()
        self.samples = defaultdict(list)
        self.stage = "initial"
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._sample, daemon=True)

    def _descendants(self):
        # psutil.children(recursive=True) 在 macOS 每次遍历整机进程表，会干扰被测的输入和缩放。
        pending = [self.pid]
        while pending:
            pid = pending.pop()
            count = self._children(pid, self._buffer, ctypes.sizeof(self._buffer))
            if count <= 0:
                continue
            children = self._buffer[:count]
            pending.extend(children)
            yield from children

    def _sample(self):
        while not self.stop.is_set():
            stage = self.stage
            qt, servo, other = footprint_mb(), 0.0, 0.0
            for pid in self._descendants():
                try:
                    if "servo" in psutil.Process(pid).name().lower():
                        servo += footprint_mb(pid)
                    else:
                        other += footprint_mb(pid)
                except psutil.NoSuchProcess, psutil.AccessDenied:
                    continue
            self.samples[stage].append([round(x, 2) for x in (qt + servo + other, qt, servo, other)])
            self.stop.wait(0.02)

    def close(self):
        self.stop.set()
        self.thread.join()
        return {key: {"peak": max(rows), "last": rows[-1], "n": len(rows)} for key, rows in self.samples.items()}


def _stats(samples):
    ordered = sorted(samples)
    return {
        "n": len(ordered),
        "p50": round(ordered[len(ordered) // 2], 3),
        "p95": round(ordered[int((len(ordered) - 1) * 0.95)], 3),
        "max": round(ordered[-1], 3),
    }


def test_full_interaction_load(ui_app, qtbot):
    """4 × 600 轮，滚轮往返、键盘与输入法、4.8 万字流式输出、连续窗口缩放、返回首页。"""
    if sys.platform != "darwin" or not servo_host_path():
        pytest.skip("需要 macOS 和 Servo 宿主")
    window = ui_app["tm"]
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    original = window.size()
    window.resize(1200, 800)
    _reset_to_empty_session(chat)
    qtbot.wait(500)
    bar = chat.chat_scroll_area.verticalScrollBar()
    sampler = _LoadSampler()
    costs = defaultdict(list)

    def timed(key, func, *args):
        # 同时报告墙钟和 UI 线程 CPU。后台抢占会拉长墙钟，两者不可相互替代。
        start = perf_counter()
        cpu_start = thread_time()
        func(*args)
        dispatch = perf_counter()
        cpu_dispatch = thread_time()
        QApplication.processEvents()
        elapsed = perf_counter() - start
        cpu_elapsed = thread_time() - cpu_start
        costs[key].append((dispatch - start) * 1000)
        costs[key + "_pump"].append(elapsed * 1000)
        costs[key + "_cpu"].append((cpu_dispatch - cpu_start) * 1000)
        costs[key + "_pump_cpu"].append(cpu_elapsed * 1000)

    sampler.thread.start()
    try:
        sessions = [_seed_history(chat, _make_messages(600, True), f"load-{i}") for i in range(4)]
        sampler.stage = "switch"
        for sid in sessions:
            chat._switch_to_session_by_id(sid)
            qtbot.waitUntil(
                lambda: (
                    chat._displayed_session_id == sid
                    and not chat._loading_session
                    and not chat._history_first_paint_gate().is_waiting
                    and bar.maximum() > 0
                    and bar.value() >= bar.maximum() - 2
                ),
                timeout=15000,
            )
            qtbot.wait(650)
        sampler.stage = "wheel"
        for step in (96, -96):
            for _ in range(90):
                timed("wheel", _wheel, chat, step)
                qtbot.wait(16)
            if step > 0:
                assert bar.maximum() - bar.value() > 4000
        qtbot.wait(750)
        # 估高行在往返期间替换为真实卡片，等距滚动并不保证两端总高度相同。
        # 保留等距回程误差，额外输入不计入 180 次耗时。仍要求三步内抵达且保持贴底。
        return_gap = bar.maximum() - bar.value()
        extra_steps = 0
        while bar.maximum() - bar.value() > 2 and extra_steps < 3:
            _wheel(chat, -96)
            extra_steps += 1
            qtbot.wait(16)
        if extra_steps:
            qtbot.wait(750)
        assert bar.maximum() - bar.value() <= 2, (return_gap, extra_steps, bar.maximum(), bar.value())

        sampler.stage = "input"
        edit = chat.input_area
        edit.setFocus()
        edit.clear()
        text = ""
        for i in range(240):
            if i % 4:
                timed("key", qtbot.keyClick, edit, Qt.Key_A)
                text += "a"
            else:
                event = QInputMethodEvent()
                event.setCommitString("中文")
                timed("ime", QApplication.sendEvent, edit, event)
                text += "中文"
        assert edit.toPlainText() == text
        edit.clear()
        qtbot.wait(300)

        sampler.stage = "stream"
        card = chat._append_assistant_message(model_name="load")
        card.start_streaming_anim()
        card.ensure_rendered()
        qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready), timeout=10000)
        content = _long_md(48000)
        for offset in range(0, len(content), 160):
            card.append_text(content[offset : offset + 160])
            qtbot.wait(8)
        card.finish_streaming()
        qtbot.waitUntil(lambda: card.height() > 3000 and not card.viewer._image.isNull(), timeout=10000)
        qtbot.wait(1000)
        sampler.stage = "height"
        start_size = window.size()
        before = card.viewer.width()
        bands = set()
        deltas = [*range(1, 25), *range(23, -1, -1)]
        for delta in deltas:
            timed("height", window.resize, start_size.width(), start_size.height() + delta * 3)
            qtbot.wait(16)
            bands.add(card.viewer._surface_height())
            if delta == 24:
                assert window.height() > start_size.height()
        qtbot.wait(500)
        assert window.size() == start_size and not card.viewer._image.isNull()
        sampler.stage = "resize"
        for delta in deltas:
            timed("resize", window.resize, start_size.width() + delta * 9, start_size.height() + delta * 3)
            qtbot.wait(16)
            if delta == 24:
                assert window.width() > start_size.width()
        qtbot.waitUntil(lambda: not chat._resize_complete_timer.isActive() and card.viewer.width() == before)
        qtbot.wait(1000)
        assert window.size() == start_size and not card.viewer._image.isNull()
        sampler.stage = "return"
        _reset_to_empty_session(chat)
        qtbot.wait(8200)
    finally:
        memory = sampler.close()
        window.resize(original)
        _reset_to_empty_session(chat)
    assert all(memory[stage]["peak"][2] > 0 for stage in ("wheel", "stream", "height", "resize"))
    print(
        "INTERACTION_LOAD",
        json.dumps({
            "bands": len(bands),
            "return_gap_px": return_gap,
            "extra_wheel_steps": extra_steps,
            "ms": {k: _stats(v) for k, v in costs.items()},
            "mib": memory,
        }),
    )


def test_idle_history_requests_verified_handoff(ui_app, qtbot, monkeypatch):
    """后台补建一张尚未滚入视口的旧回复，必须先安装与滚轮路径相同的首帧遮罩。"""
    from plugins.qt_frontend.widgets.history_span import HistoryCardCover

    if sys.platform != "darwin" or not servo_host_path():
        pytest.skip("需要 macOS 和 Servo 宿主")
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    try:
        sid = _seed_history(chat, _make_messages(50, True), "idle-reuse")
        chat._switch_to_session_by_id(sid)
        qtbot.waitUntil(
            lambda: (
                chat._displayed_session_id == sid and not chat._loading_session
                and not chat._history_first_paint_gate().is_waiting
                and not chat._resize_complete_timer.isActive()
            ),
            timeout=15000,
        )
        # 选取确定的未展示槽位，避免依赖设备空闲配额以及池中何时恰好有可借网页。
        index = 1
        assert chat._batch_cards[index] is None
        chat._expand_history_at(index)
        slot = chat._batch_placeholders[index]
        anchor = chat.chat_layout.indexOf(slot)
        assert anchor >= 0
        with monkeypatch.context() as m:
            m.setattr(chat, "_has_recent_user_scroll_input", lambda: False)
            m.setattr(chat, "_seeding_history", True, raising=False)
            assert chat._restore_pending_placeholder_batches([(index, anchor)]) == 1
        card = chat._batch_cards[index][0]
        cover = card.__dict__.get("_history_cover")
        if card.viewer is not None:
            cover = card.viewer.page().__dict__.get("_history_cover")
        assert isinstance(cover, HistoryCardCover)
    finally:
        _reset_to_empty_session(chat)
