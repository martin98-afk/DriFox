"""真实输入控件的历史助手还原与采纳提示。"""

import pytest
from PyQt5.QtCore import Qt

from plugins.qt_frontend.utils.design_tokens import Animations, Colors
from plugins.qt_frontend.widgets import bottom_input_area as composer


def test_history_matches_by_marker_and_keeps_names_and_boundaries(qtbot, monkeypatch):
    edit = composer.SendableTextEdit()
    qtbot.addWidget(edit)
    names = {f"智能体{i:04d}": "#3366aa" for i in range(1000)}
    names.update(dict.fromkeys(("空", "空 团队", "阿明", "🦊", "a+b", "甲 @乙", "乙"), "#1180aa"))
    monkeypatch.setattr(edit, "_collect_assistant_name_colors", names.copy)
    text = "问下@空 团队，@空[[示例.py]] @a+b。@🦊 @甲 @乙 @阿明X a@空 _@空 @@空 @空"
    edit.load_history([dict(text=text, attachments=["示例.py"])])
    patterns = []
    find = composer.re.finditer

    def trace(pattern, string, *args):
        if string == text:
            patterns.append(pattern)
        return find(pattern, string, *args)

    monkeypatch.setattr(composer.re, "finditer", trace)
    qtbot.keyClick(edit, Qt.Key_Up)
    assert len(patterns) <= 1
    assert edit.toPlainText() == text
    assert edit.document().toRawText() == "问下\ufffc，\ufffc\ufffc \ufffc。\ufffc \ufffc @阿明X a@空 _@空 @@空 \ufffc"
    assert edit.inline_file_paths() == ["示例.py"]
    assert edit.textCursor().atEnd()
    qtbot.keyClick(edit, Qt.Key_Escape)
    assert edit.document().isEmpty()


@pytest.mark.parametrize(
    ("surface", "foreground", "accent"),
    [
        ("#ffffff", "rgb(20, 27, 41)", "#2863ef"),
        ("#172439", "rgba(238, 242, 246, 1)", "#7e91ff"),
    ],
)
def test_hint_readable_during_motion_and_acceptance(qtbot, qapp, monkeypatch, surface, foreground, accent):
    edit = composer.SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(680, 64)
    edit.send_btn.hide()
    edit._agent_combo.hide()
    edit.setStyleSheet(f"background: {surface}; border: none;")
    edit.show()
    qapp.processEvents()
    monkeypatch.setattr(Colors, "INPUT_TEXT", foreground)
    monkeypatch.setattr(Colors, "TEXT_ACCENT", accent)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    text = "再对比一下操作耗时"
    edit.set_suggestion_text(text)
    hint, _, box = edit._suggestion_hint_box()
    motion = edit._hint_motion
    assert "Tab" in hint and motion.state()
    bounds = box.toAlignedRect().adjusted(5, 2, -5, -2)

    def capture():
        frame = edit.viewport().grab(bounds).toImage()
        pixels = [frame.pixelColor(x, y).lightness() for x in range(frame.width()) for y in range(frame.height())]
        # 只取胶囊内侧。文字若沿用半透明描边，字形和底色最大亮度差仅约 28。
        assert max(pixels) - min(pixels) > 85
        return frame

    first = capture()
    motion.setCurrentTime(motion.duration() // 2)
    assert first != capture() and edit._suggestion_hint_box()[2] == box
    qtbot.keyClick(edit, Qt.Key_Tab)
    assert edit.toPlainText() == text and not motion.state()
    assert edit._suggestion_box is None
    edit.undo()
    assert edit._suggestion_text == text and not motion.state()
    edit.set_suggestion_text("另一条推荐")
    assert edit._hint_motion is motion and motion.state()
    edit.hide()
    assert not motion.state()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    edit.show()
    edit.set_suggestion_text("关闭动效")
    assert not motion.state() and edit._suggestion_box == edit._suggestion_hint_box()
