"""完整聊天主窗口中的长会话滚动和流式输出，显式启用后运行。"""

import json
import os
from pathlib import Path
import statistics
import sys
import time

import psutil
import pytest

from tests.perf.test_servo_shared_canvas import cpu_ms, p95
from tests.ui.test_scroll_stability import _wheel, chat  # noqa: F401
from tools.perf.benchmark_core import footprint_mb


@pytest.mark.ui
@pytest.mark.skipif(sys.platform != "darwin" or not os.getenv("DRIFOX_CANVAS_SESSION"), reason="显式运行主窗口基准")
def test_long_chat_scroll_stream(chat, qtbot):
    from app.widgets.card_viewers import CodeWebViewer
    from app.widgets.servo_view import servo_host_path

    enabled = os.environ.get("DRIFOX_SERVO_SHARED_CANVAS", "1") != "0"
    body = chat.chat_scroll_area.widget()
    bar = chat.chat_scroll_area.verticalScrollBar()

    def visible_viewers():
        return [v for v in body.findChildren(CodeWebViewer) if v._is_js_ready and not v.visibleRegion().isEmpty()]

    qtbot.waitUntil(lambda: bool(visible_viewers()), timeout=10000)
    view = visible_viewers()[-1]
    assert view._shared_canvas == enabled
    host = psutil.Process(int(view._process.processId()))
    assert Path(host.exe()).samefile(servo_host_path())
    processes = (host, psutil.Process())
    qtbot.wait(500)

    def usage():
        return [cpu_ms(p) for p in processes]

    def footprint():
        return [round(footprint_mb(p.pid), 2) for p in processes]

    def elapsed(start):
        return [b - a for a, b in zip(start, usage())]

    def run_wheel():
        memory, gaps, offsets = [], [], []
        initial = usage()
        start = time.perf_counter()
        for dy in [96] * 120 + [-96] * 135:
            before = time.perf_counter()
            _wheel(chat, dy)
            qtbot.wait(16)
            gaps.append((time.perf_counter() - before) * 1000)
            offsets.append(bar.maximum() - bar.value())
            if len(gaps) % 10 == 0:
                memory.append(footprint())
        qtbot.wait(450)
        assert max(offsets) > 2000 and bar.maximum() - bar.value() <= 2
        return dict(
            seconds=round(time.perf_counter() - start, 3),
            max_offset=max(offsets),
            tick_p95_ms=p95(gaps),
            cpu_ms=elapsed(initial),
            mib=[statistics.median(v) for v in zip(*memory)],
        )

    scroll = run_wheel()
    card = chat._append_assistant_message()
    card.start_streaming_anim()
    card.append_text("开始。")
    qtbot.waitUntil(
        lambda: (
            card.viewer is not None
            and card.viewer._is_js_ready
            and bool(card.viewer._run_js_sync("document.body.innerText.includes('开始。')"))
        ),
        timeout=10000,
    )
    view = card.viewer
    assert view._shared_canvas == enabled and int(view._process.processId()) == host.pid
    frames = []
    view.framePresented.connect(lambda: frames.append(time.perf_counter()))
    chunks = [chr(0x4E00 + i) * 4 for i in range(80)]
    initial = usage()
    start = time.perf_counter()
    for chunk in chunks:
        card.append_text(chunk)
        qtbot.wait(35)
    qtbot.waitUntil(lambda: "".join(chunks) in (view._run_js_sync("document.body.innerText") or ""), timeout=10000)
    qtbot.wait(300)
    assert len(frames) > 1 and not view._image.isNull()
    stream = dict(
        seconds=round(time.perf_counter() - start, 3),
        cpu_ms=elapsed(initial),
        mib=footprint(),
        frames=len(frames),
        present_gap_p95_ms=p95([(b - a) * 1000 for a, b in zip(frames, frames[1:])]),
        bottom_gap=bar.maximum() - bar.value(),
    )
    assert stream["bottom_gap"] <= 2
    card.finish_streaming()
    assert not view._error
    print("WINDOW_RESULT", json.dumps(dict(shared=enabled, scroll=scroll, stream=stream)), flush=True)
