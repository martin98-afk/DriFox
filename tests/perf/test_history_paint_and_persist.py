"""历史行带绘制、后台落盘入队。真实 Qt 离屏绘制，存储队列只接收快照。"""

from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace
from typing import cast

import pytest

pytestmark = pytest.mark.perf


def _measure(label, action):
    times = []
    for _ in range(17):
        start = perf_counter_ns()
        action()
        times.append((perf_counter_ns() - start) / 1e6)
    print(f"{label} median_ms={median(times[2:]):.3f}")


@pytest.mark.parametrize("nested", [False, True])
def test_enqueue_history(nested):
    from plugins.conversation_engine.core.conversation.backend import ChatBackend

    messages = []
    for i in range(2000):
        msg = {"role": "assistant", "content": f"结果 {i}", "elapsed": 0.1, "ts_ms": i}
        if nested:
            msg["tool_calls"] = [{"id": str(i), "function": {"name": "read", "arguments": "{}"}}]
            msg["content"] = [{"type": "text", "text": msg["content"]}]
        messages.append(msg)
    session = SimpleNamespace(session_id="test", messages=messages)
    # 计时覆盖实际组装，排除线程调度、队列等待及 SQLite 波动。
    capture = []
    backend = SimpleNamespace(
        _history_manager=SimpleNamespace(writes_message_log=True),
        get_session_project=lambda sid: "",
        _queue_runner_session_persist=lambda hm, snapshot, event: capture.append(snapshot),
    )

    def save():
        capture.clear()
        ChatBackend._persist_runner_session(cast(ChatBackend, backend), session, asynchronous=True)

    save()
    _measure(f"enqueue-2000-nested-{nested}", save)
    frozen = capture[0]["messages"]
    assert frozen == messages and frozen is not messages
    assert all(a is not b for a, b in zip(frozen, messages, strict=True))
    if nested:
        messages[-1]["tool_calls"][0]["function"]["name"] = "write"
        assert frozen[-1]["tool_calls"][0]["function"]["name"] == "read"


@pytest.mark.parametrize("ratio", [1.0, 1.5, 2.0])
def test_history_paint(qapp, ratio):
    from collections import Counter

    from PyQt5.QtCore import QRect, Qt
    from PyQt5.QtGui import QImage, QPainter

    from plugins.qt_frontend.widgets.history_scene import RasterScene, RowCache

    width, height = int(800 * ratio), int(600 * ratio)
    image = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.white)
    painter = QPainter(image)
    # 有的离屏平台不绘制系统字体。每行额外画不同的色块，避免退化为相同的纯白行带。
    for y in range(1, height, 25):
        painter.fillRect(9, y, 15 + y % 280, 5, Qt.GlobalColor.blue)
        painter.fillRect(315, y, 100 + y % 73, 7, Qt.GlobalColor.darkGray)
        painter.drawText(10, y, f"第 {y} 行 History · 多行回复与代码片段")
    painter.end()
    pixels = image.constBits()
    assert pixels is not None
    data = pixels.asstring(image.sizeInBytes())
    scene = RasterScene(memoryview(data), width, height, image.format(), incremental=True)
    assert len({strip for _, _, strip in scene.commands}) == len(scene.commands)
    target = QImage(image.size(), image.format())
    target.setDevicePixelRatio(ratio)
    rect = QRect(0, 0, 800, 600)
    users = Counter({strip: 2 for _, _, strip in scene.commands})
    cache = RowCache(users, budget=image.sizeInBytes())
    for label, rows in (("uncached", None), ("cached", cache), ("adaptive", RowCache(users, adaptive=True))):
        target.fill(Qt.GlobalColor.transparent)
        painter = QPainter(target)
        try:

            def paint():
                for _ in range(10):
                    scene.paint(painter, rect, width, ratio, rows)

            _measure(f"paint-10-{ratio}x-{label}", paint)
        finally:
            painter.end()
        assert target == image
