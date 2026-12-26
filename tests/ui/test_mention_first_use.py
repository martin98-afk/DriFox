"""在离屏主窗口驱动输入链路的首次 @，使用独立的临时工作目录。"""

from time import perf_counter

import pytest
from PyQt5.QtCore import QTimer


@pytest.mark.ui
def test_mention_open_during_quick_typing(ui_app, qtbot, monkeypatch, tmp_path):
    host = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not host._initialization_in_progress, timeout=30000)
    for group in range(40):
        directory = tmp_path / f"dir-{group:02d}"
        directory.mkdir()
        for index in range(120):
            (directory / f"file-{index:03d}.py").touch()
    monkeypatch.setattr(host, "_get_current_workdir", lambda: str(tmp_path))
    samples = [perf_counter()]
    timer = QTimer()
    timer.timeout.connect(lambda: samples.append(perf_counter()))
    timer.start(8)
    try:
        host.input_area.atTriggered.emit("")
        host.input_area.atTriggered.emit("file-011")
        card = host._file_mention_card
        qtbot.waitUntil(lambda: not card._cache_dirty and card.isVisible(), timeout=10000)
        qtbot.wait(100)
        assert not card._indicator.isVisible()
        matches = [row for row in card._filtered_items if row["type"] == "file"]
        assert len(matches) == 40 and all(row["name"] == "file-011.py" for row in matches)
        gaps = [(b - a) * 1000 for a, b in zip(samples, samples[1:])]
        print(f"首次 @ 搜索 4800 文件，最大心跳间隔 {max(gaps):.1f} ms")
    finally:
        timer.stop()
        host.input_area.atDismissed.emit()
