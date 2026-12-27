"""离屏回放批量引用、文件更改展开。时间仅作观察，测试断言数据和可操作性。"""

from importlib import import_module
from pathlib import Path
from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QEventLoop, Qt, QTimer
from PyQt5.QtWidgets import QScrollArea

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from tests.widgets.test_attachment_feedback import _Attachments

pytestmark = pytest.mark.perf


def test_replace_many_references(qtbot):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    host = _Attachments(edit)
    paths = [str(Path("src") / f"part{i}.py") for i in range(1200)]
    names = [Path(p).name for p in paths]
    kept = paths[::2]
    text = " ".join(f"[[{name}]]" for name in names[::2])
    samples = []
    for _ in range(12):
        host._attachments = paths.copy()
        edit._last_placeholder_names = names
        start = perf_counter()
        edit._sync_placeholder_removals(text)
        samples.append((perf_counter() - start) * 1000)
        assert host._attachments == kept
    print(f"1200 个引用间隔删除一半，中位 {median(samples[2:]):.3f} ms")


def test_send_many_references(qtbot):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    host = _Attachments(edit)
    paths = [str(Path("repo") / f"part{i}.py") for i in range(1200)]
    text = " ".join(f"[[{Path(p).name}]]" for p in reversed(paths))
    samples = []
    for _ in range(12):
        start = perf_counter()
        message = host._build_user_text_with_attachments(text, paths)
        samples.append((perf_counter() - start) * 1000)
        assert message == " ".join(reversed(paths))
    print(f"1200 个引用构造发送文本，中位 {median(samples[2:]):.3f} ms")


def test_file_rows_ready(qapp, qtbot, tmp_path):
    module = import_module("plugins.system-file-changes.ui.changes_panel")
    area = QScrollArea()
    qtbot.addWidget(area)
    area._get_current_workdir = lambda: tmp_path
    area.setWidgetResizable(True)
    area.resize(640, 450)
    area.show()
    rows = [
        dict(path=str(tmp_path / "pkg" / f"view{i}.py"), additions=i, deletions=i % 4, operations=[])
        for i in range(160)
    ]
    dispatch, ready, gaps, heights = [], [], [], []
    for _ in range(5):
        panel = module.FileChangesPanel(area)
        panel.set_changes(rows, area, "s")
        area.setWidget(panel)
        qapp.processEvents()
        loop = QEventLoop()
        timer = QTimer()
        timer.setTimerType(Qt.PreciseTimer)
        timer.timeout.connect(lambda: ticks.append(perf_counter()))
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        changes = []

        def observe():
            changes.append(panel.files.count())
            if changes[-1] == len(rows):
                loop.quit()

        panel.heightChanged.connect(observe)
        ticks = [perf_counter()]
        timer.start(8)
        timeout.start(5000)
        panel.toggle_files()
        dispatch.append((perf_counter() - ticks[0]) * 1000)
        if panel.files.count() != len(rows):
            loop.exec_()
        timer.stop()
        timeout.stop()
        ticks.append(perf_counter())
        ready.append((ticks[-1] - ticks[0]) * 1000)
        gaps.append(max(y - x for x, y in zip(ticks, ticks[1:])) * 1000)
        heights.append(len(changes))
        assert panel.files.count() == len(rows)
        assert panel.files.itemAt(len(rows) - 1).widget().isVisible()
        panel.deactivate()
    for key, times in (("派发", dispatch), ("末行可用", ready), ("最长心跳间隔", gaps)):
        print(f"160 文件展开 {key} 中位 {median(times[1:]):.2f} ms  最慢 {max(times):.2f} ms")
    print("高度通知次数", heights)
