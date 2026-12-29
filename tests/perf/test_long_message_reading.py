"""同机离屏对照。包含设置正文、各步尺寸变化、倒序查找和当轮重绘。"""

from statistics import median
from time import perf_counter_ns

import pytest

from plugins.qt_frontend.widgets.card_viewers import PlainTextViewer
from plugins.qt_frontend.widgets.message_search import highlight_user_text


@pytest.mark.perf
@pytest.mark.parametrize("separator", [" ", "\n"])
def test_visible_text_cost(qapp, qtbot, separator):
    text = ("日志 🐾 中文日志 0123456789 Project 工作区 一般内容 abcdefg" + separator) * 3000
    costs = []
    for _ in range(4):
        viewer = PlainTextViewer(initial_cap=600)
        qtbot.addWidget(viewer)
        viewer.show()
        qapp.processEvents()

        def frame(action, *args):
            start = perf_counter_ns()
            action(*args)
            qapp.processEvents()
            assert not viewer.grab().isNull()
            return (perf_counter_ns() - start) / 1e6

        load = frame(viewer.set_text, text)
        resize = [frame(viewer.set_width_cap, w) for w in (535, 555, 575, 590, 610, 645, 660)]
        edit = viewer.text_edit
        assert edit is not None
        viewport = edit.viewport()
        assert viewport is not None
        jump = frame(highlight_user_text, edit, "工作区", 2999)
        assert edit.cursorRect().intersects(viewport.rect())
        assert viewer.get_plain_text() == text
        costs.append((load, median(resize), jump))
        viewer.close()
        viewer.deleteLater()
    print(f"READING {separator!r} 首帧、逐步调宽、末项查找 ms", [round(median(v), 2) for v in zip(*costs[1:])])
