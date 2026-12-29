"""实测用户消息带多份行内附件时的建卡、调宽和长草稿的首次恢复。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent, Qt
from PyQt5.QtTest import QTest

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.qt_frontend.widgets.message_card import MessageCard

pytestmark = pytest.mark.perf


@pytest.mark.parametrize("count", [12, 80])
def test_inline_attachments(qapp, qtbot, count):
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
        viewer.set_width_cap(640)
        card.show()
        qapp.processEvents()
        built = perf_counter()
        for width in range(638, 618, -2):
            viewer.set_width_cap(width)
        end = perf_counter()
        timings.append(((built - start) * 1000, (end - built) * 100))
        assert viewer.text_edit.document().toRawText().count("\ufffc") == count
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
        start = perf_counter()
        QTest.keyClick(edit, Qt.Key.Key_Up)
        assert not edit.viewport().grab().isNull()
        times.append((perf_counter() - start) * 1000)
        assert edit.document().toRawText().replace("\u2029", "\n") == text
        assert edit.textCursor().atEnd() and edit.cursorRect().intersects(edit.viewport().rect())
        edit.hide()
    print(f"5000 行草稿 {space!r} 首帧中位 {median(times):.2f} ms，最慢 {max(times):.2f} ms")
