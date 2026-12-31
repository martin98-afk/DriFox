"""真实主窗撤回长消息后连续调宽，输入和滚动应始终对应屏内文字。"""

from statistics import median
from time import perf_counter
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QPoint, Qt


@pytest.mark.ui
def test_undo_long_input_and_resize_window(ui_app, qtbot, qapp):
    chat, window = ui_app["chat_window"], ui_app["tm"]
    editor = chat.input_area
    qtbot.waitUntil(lambda: not chat._initialization_in_progress and editor.isVisible(), timeout=30000)
    original = window.size()
    text = "[[文字占位]]\n" + "中文日志🥕 0123456789 abcdefghijklmnopqrstuvwxyz\n" * 3000 + "最后一行"
    doc, viewport = editor.document(), editor.viewport()
    initial = editor.toPlainText()
    sizes = set()
    elapsed = []

    def settled():
        return not editor._draft_layout.isActive()

    def check_position():
        assert editor.textCursor().atEnd() and editor.cursorRect().intersects(viewport.rect())
        hit = editor.cursorForPosition(QPoint(8, 12))
        assert hit.block().isVisible() and hit.blockNumber() > 2900

    try:
        window.resize(1240, 800)
        qtbot.wait(150)
        chat._restore_input_after_undo(SimpleNamespace(), raw_text=text, atts=[])
        check_position()
        qtbot.waitUntil(settled, timeout=6000)
        check_position()
        for width in range(1200, 900, -20):
            start = perf_counter()
            window.resize(width, 800)
            qapp.processEvents()
            elapsed.append((perf_counter() - start) * 1000)
            sizes.add(viewport.width())
            check_position()
        assert len(sizes) > 1
        qtbot.keyClick(editor, Qt.Key.Key_X)
        qtbot.waitUntil(settled, timeout=6000)
        check_position()
        assert doc.toPlainText() == text + "x"
        editor.undo()
        assert editor.toPlainText() == text
        print(f"主窗连续调宽 {len(sizes)} 个输入区宽度，中位 {median(elapsed):.2f} ms，最大 {max(elapsed):.2f} ms")
    finally:
        editor.setPlainText(initial)
        window.resize(original)
