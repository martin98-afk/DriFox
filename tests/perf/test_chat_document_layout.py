"""实测用户消息带多份行内附件时的建卡、调宽和长草稿的首次恢复。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent, Qt

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.qt_frontend.widgets.message_card import MessageCard

pytestmark = pytest.mark.perf


@pytest.mark.parametrize("count", [12, 80])
def test_inline_attachments(qapp, count):
    names = [f"日志{i:03}.txt" for i in range(count)]
    paths = [f"src/{name}" for name in names]
    raw = "对比 " + " ".join(f"[[{name}]]" for name in names)
    timings = []
    for _ in range(6):
        start = perf_counter()
        card = MessageCard("user", animate_entry=False)
        card.set_input_attachments(raw, paths, [], "对比 " + " ".join(paths))
        card.finish_streaming()
        viewer = card.viewer
        assert viewer is not None
        viewer.set_width_cap(640)
        card.show()
        qapp.processEvents()
        built = perf_counter()
        for width in range(638, 618, -2):
            viewer.set_width_cap(width)
        end = perf_counter()
        timings.append(((built - start) * 1000, (end - built) * 100))
        assert viewer.text_edit is not None
        doc = viewer.text_edit.document()
        assert doc is not None and doc.toRawText().count("\ufffc") == count
        assert viewer.get_plain_text() == "对比 " + " ".join(names)
        card.close()
        card.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    build, resize = zip(*timings[1:], strict=True)
    print(f"{count} 份行内附件，建卡显示中位 {median(build):.2f} ms，单步调宽均值的中位数 {median(resize):.2f} ms")


@pytest.mark.parametrize("space", [" ", "\xa0"])
def test_restore_formatted_log(qapp, qtbot, space):
    times = []
    for i in range(5):
        edit = SendableTextEdit()
        qtbot.addWidget(edit)
        edit.resize(640, 50)
        edit.show()
        qapp.processEvents()
        text = (f"第{i}轮{space}中文日志🥕 0123456789 abcdefghijklmnopqrstuvwxyz\n" * 5000) + "汇总"
        edit.load_history([text])
        viewport = edit.viewport()
        assert viewport is not None
        start = perf_counter()
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        assert not viewport.grab().isNull()
        times.append((perf_counter() - start) * 1000)
        doc = edit.document()
        assert doc is not None and doc.toRawText().replace("\u2029", "\n") == text
        assert edit.textCursor().atEnd() and edit.cursorRect().intersects(viewport.rect())
        edit.hide()
    print(f"5000 行草稿 {space!r} 首帧中位 {median(times):.2f} ms，最慢 {max(times):.2f} ms")


def test_chat_resize_work(qapp, qtbot, monkeypatch):
    """每轮调宽包含全量宽度同步和恢复收尾，只计每段回调占用的时间。"""
    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import QScrollArea, QWidget

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow, ResizeOrchestrator
    from plugins.qt_frontend.widgets.message_card import user_bubble_target_width
    from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout

    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    win._is_destroyed = False
    win._restore_epoch = 0
    win._height_batch = None
    win._ensure_height_batch = lambda: None
    monkeypatch.setattr(ResizeOrchestrator.get_instance(), "is_current", lambda _: True)
    area = win.chat_scroll_area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    container = win.chat_container = QWidget()
    layout = win.chat_layout = ChatMessageLayout(container, area)
    area.setWidget(container)
    names = [f"日志{i:03}.txt" for i in range(10)]
    raw = "对比 " + " ".join(f"[[{name}]]" for name in names)
    cards = []
    for _ in range(18):
        card = MessageCard("user", parent=container, animate_entry=False)
        card.set_input_attachments(raw, [f"src/{name}" for name in names], [], raw)
        card.finish_streaming()
        layout.addWidget(card)
        cards.append(card)
    area.resize(820, 650)
    area.show()
    qapp.processEvents()
    peak, totals, counts = [], [], []
    for width in [700, 820] * 6:
        area.resize(width, 650)
        qapp.processEvents()
        callbacks = [win._sync_all_cards_width]
        periods = []
        with monkeypatch.context() as scoped:
            scoped.setattr(QTimer, "singleShot", staticmethod(lambda ms, fn: callbacks.append(fn)))
            while callbacks:
                fn = callbacks.pop(0)
                start = perf_counter()
                fn()
                periods.append((perf_counter() - start) * 1000)
        viewport = area.viewport()
        assert viewport is not None
        expected = user_bubble_target_width(viewport.width()) & ~3
        assert all(card._last_synced_width == expected for card in cards)
        assert not win._restore_queue and not win._sync_width_queue
        peak.append(max(periods))
        totals.append(sum(periods))
        counts.append(len(periods))
    print(
        f"18 张消息调宽，最慢回调中位 {median(peak[2:]):.2f} ms，"
        f"总计中位 {median(totals[2:]):.2f} ms，回调数中位 {median(counts[2:])}"
    )
