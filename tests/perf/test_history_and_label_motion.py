"""隔离测量会话过渡绘制、旧占位释放及长标题改宽。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtGui import QPainter, QPixmap
from PyQt5.QtWidgets import QVBoxLayout, QWidget

pytestmark = pytest.mark.perf


def _report(name, samples):
    print(f"{name} 中位 {median(samples[1:]):.3f} ms 最慢 {max(samples[1:]):.3f} ms")


def test_cover_paint(qapp, qtbot, monkeypatch):
    from plugins.qt_frontend.widgets import history_first_paint as hfp

    class Viewport(QWidget):
        count = 0

        def paintEvent(self, event):
            self.count += 1
            QPainter(self).fillRect(event.rect(), self.palette().base())

    monkeypatch.setattr(hfp, "_cover_background", lambda: "#222222")
    host = Viewport()
    qtbot.addWidget(host)
    host.resize(1200, 800)
    layer = hfp._FirstPaintCover(host)
    layer.setGeometry(host.rect())
    frame = QPixmap(host.size())
    frame.fill(host.palette().base().color())
    layer.show_previous_frame(frame, ready=True)
    host.show()
    qapp.processEvents()
    host.count = 0
    samples = []
    for i in range(31):
        start = perf_counter()
        layer._set_frame_opacity(1 - i / 32)
        qapp.processEvents()
        samples.append((perf_counter() - start) * 1000)
    _report(f"等待遮罩 31 帧，父层绘制 {host.count} 次", samples)


def test_span_release(qapp, qtbot):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.qt_frontend.widgets.history_span import HistorySpan

    host = QWidget()
    qtbot.addWidget(host)
    host.setStyleSheet("QWidget { background: #333; }")
    layout = host.chat_layout = QVBoxLayout(host)
    host.show()
    samples = []
    for _ in range(13):
        spans = [HistorySpan(host) for _ in range(240)]
        for span in spans:
            layout.addWidget(span)
        qapp.processEvents()
        start = perf_counter()
        for span in spans:
            OpenAIChatToolWindow._remove_placeholder_widget(host, span)
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        samples.append((perf_counter() - start) * 1000)
        assert not layout.count()
    _report("240 个旧占位移除并销毁", samples)


@pytest.mark.parametrize("highlight", [False, True])
def test_label_drag(qapp, qtbot, highlight):
    from plugins.qt_frontend.widgets.elided_label import _ElidedLabel

    host = QWidget()
    qtbot.addWidget(host)
    labels = []
    for i in range(32):
        title = f"项目 {i} / " + "插件/工作区/" * 24 + "模型目录" + "/外部目录" * 36
        label = _ElidedLabel(title, host)
        label.setGeometry(0, i * 24, 320, 24)
        if highlight:
            label.setHighlights(["模型"], "#ff7700")
        labels.append(label)
    host.resize(540, 768)
    host.show()
    qapp.processEvents()
    samples = []
    for width in range(320, 480, 4):
        start = perf_counter()
        for label in labels:
            label.resize(width, 24)
        samples.append((perf_counter() - start) * 1000)
        qapp.processEvents()
    _report(f"32 行长路径连续改宽，高亮={highlight}", samples)
    if highlight:
        assert all("模型" in label.text() for label in labels)


def test_initial_history_range(qapp, qtbot, monkeypatch):
    from PyQt5.QtWidgets import QScrollArea

    from plugins.qt_frontend.widgets import history_prefetch
    from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout
    from tests.widgets.test_history_jump_chunked_load import _make_win

    monkeypatch.setattr(history_prefetch, "seed_history", lambda _: None)
    sizes = []

    class RecordingLayout(ChatMessageLayout):
        def setGeometry(self, rect):
            super().setGeometry(rect)
            sizes.append(self.count())

    win = _make_win(batch_count=0)
    win._estimate_batch_height = lambda _: 120
    win._message_batch = [None] * 100000
    samples = []
    for _ in range(13):
        area = QScrollArea()
        qtbot.addWidget(area)
        area.resize(800, 540)
        area.setWidgetResizable(True)
        win.chat_scroll_area = area
        win.chat_container = QWidget()
        layout = win.chat_layout = RecordingLayout(win.chat_container, area)
        area.setWidget(win.chat_container)
        area.show()
        qapp.processEvents()
        win._batch_cards = [None] * 100000
        win._batch_placeholders = {}
        win._visible_batch_start = 99990
        win._history_drag_full = False
        sizes.clear()
        start = perf_counter()
        win._prepare_history_drag_range()
        samples.append((perf_counter() - start) * 1000)
        assert sizes and set(sizes) == {49}
        assert layout.count() == 49
        assert sorted(win._batch_placeholders) == list(range(0, 99990, 2048))
        area.close()
    _report(f"十万批历史初始滚动范围，末轮几何更新 {len(sizes)} 次", samples)
