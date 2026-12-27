"""首页快捷操作只追加草稿，搜索归左侧会话树。"""

from types import SimpleNamespace

from PyQt5.QtWidgets import QTextEdit


def test_home_action_preserves_selection_and_does_not_send(qtbot):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    editor = QTextEdit()
    qtbot.addWidget(editor)
    editor.setPlainText("原有草稿")
    editor.selectAll()
    window = SimpleNamespace(input_area=editor)
    OpenAIChatToolWindow.handle_recommended_question(window, "请审查改动。", "draft")
    assert editor.toPlainText() == "原有草稿\n请审查改动。"
    editor.undo()
    assert editor.toPlainText() == "原有草稿"
