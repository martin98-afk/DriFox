"""离屏测量长草稿恢复、拖动调宽和松手后补排的同步成本。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import Qt

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit

pytestmark = pytest.mark.perf


@pytest.mark.parametrize(("rows", "copies"), [(5000, 2), (220, 30), (16, 500)])
def test_draft_resize(qtbot, qapp, rows, copies):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(680, 60)
    edit.show()
    qapp.processEvents()
    doc, viewport = edit.document(), edit.viewport()
    assert doc is not None and viewport is not None
    row = "中文日志🥕 0123456789 abcdefghijklmnopqrstuvwxyz" * copies + "\n"
    text = row * rows + "结果"

    def settle():
        # 手动推进同一批回调，单独记录最慢一批，不把定时器等候算作主线程阻塞。
        layout = getattr(edit, "_draft_layout", None)
        batches = []
        while layout and layout.tail_row:
            start = perf_counter()
            layout._step()
            qapp.processEvents()
            batches.append((perf_counter() - start) * 1000)
            assert len(batches) <= rows
        assert doc.begin().isVisible() and doc.toPlainText() == text
        return batches

    edit.load_history([text])
    start = perf_counter()
    qtbot.keyClick(edit, Qt.Key.Key_Up)
    assert not viewport.grab().isNull()
    first = (perf_counter() - start) * 1000
    restore = settle()
    elapsed = []
    for width in range(640, 544, -12):
        start = perf_counter()
        edit.resize(width, edit.height())
        qapp.processEvents()
        assert not viewport.grab().isNull()
        elapsed.append((perf_counter() - start) * 1000)
    after = settle()
    assert edit.textCursor().atEnd() and edit.toPlainText() == text and not doc.isModified()
    print(
        f"{rows} 段 {len(text)} 字符，首帧 {first:.2f} ms，调宽中位 {median(elapsed):.2f} ms，"
        f"调宽最大 {max(elapsed):.2f} ms，补排最大 {max(restore + after, default=0):.2f} ms，"
        f"调宽后补排合计 {sum(after):.2f} ms，光标可见 {edit.cursorRect().intersects(viewport.rect())}"
    )
