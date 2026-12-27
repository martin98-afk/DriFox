"""真实成果栏。计入 Qt 离屏布局、图片就绪与界面线程事件间隔。"""

from importlib import import_module
from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent, Qt, QTimer
from PyQt5.QtGui import QImage
from PyQt5.QtWidgets import QLabel

module = import_module("plugins.artifacts-manager.ui.artifact_panel")
pytestmark = pytest.mark.perf


def test_gallery_decode(qapp, qtbot, tmp_path):
    image = QImage(3840, 2160, QImage.Format_RGB32)
    image.fill(Qt.blue)
    paths = [tmp_path / f"view-{i}.png" for i in range(6)]
    assert image.save(str(paths[0]))
    data = paths[0].read_bytes()
    for path in paths[1:]:
        path.write_bytes(data)
    del image
    panel = module.InlineArtifactPanel()
    qtbot.addWidget(panel)
    panel.resize(780, 300)
    panel.set_tabbed(True)
    panel.show()
    qapp.processEvents()
    timer = QTimer(panel)
    timer.setTimerType(Qt.PreciseTimer)
    timer.timeout.connect(lambda: ticks.append(perf_counter()))
    ticks = [perf_counter()]
    timer.start(8)
    panel.update_artifacts([dict(path=str(path)) for path in paths])
    dispatched = perf_counter()

    def ready():
        labels = panel._thumb_strip.findChildren(QLabel, "artifactThumbnail")
        return len(labels) == len(paths) and all(thumb.pixmap() is not None for thumb in labels)

    qtbot.waitUntil(ready, timeout=10000)
    timer.stop()
    ticks.append(perf_counter())
    gap = max(b - a for a, b in zip(ticks, ticks[1:]))
    print(
        f"6 张 4K PNG 派发 {(dispatched - ticks[0]) * 1000:.2f} ms  "
        f"全部就绪 {(ticks[-1] - ticks[0]) * 1000:.2f} ms  最长心跳间隔 {gap * 1000:.2f} ms"
    )


def test_results_reorder(qapp, qtbot):
    panel = module.InlineArtifactPanel()
    qtbot.addWidget(panel)
    panel.resize(620, 880)
    panel.set_tabbed(True)
    rows = [dict(path=f"src/report-{i:02}.md", description="离屏回放", size=128) for i in reversed(range(20))]
    panel.update_artifacts(rows)
    panel.show()
    qapp.processEvents()
    for name in ("单行更新", "切换排序"):
        durations = []
        for n in range(17):
            start = perf_counter()
            if name == "单行更新":
                rows[-1] = dict(rows[-1], size=256 + n)
                panel.update_items([rows[-1]])
            else:
                panel._set_sort_mode("added" if n % 2 else "name")
            qapp.processEvents()
            assert not panel.grab().isNull()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            durations.append((perf_counter() - start) * 1000)
        assert panel._list_layout.count() == len(rows)
        print(f"20 个成果{name}含布局和绘制，中位 {median(durations[2:]):.2f} ms  最慢 {max(durations):.2f} ms")
