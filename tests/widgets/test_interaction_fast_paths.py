"""用实际 Qt 几何和逐包渲染结果约束常用交互的优化。"""

from types import SimpleNamespace
from typing import cast

import pytest
from PyQt5.QtWidgets import QScrollArea, QWidget


def test_history_split_publishes_only_complete_layout(qapp, qtbot):
    from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout
    from tests.widgets.test_history_jump_chunked_load import _make_win

    sizes = []

    class RecordingLayout(ChatMessageLayout):
        def setGeometry(self, rect):
            super().setGeometry(rect)
            sizes.append((self.count(), self.sizeHint().height()))

    area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(900, 600)
    win = _make_win()
    win.chat_container = QWidget()
    layout = win.chat_layout = RecordingLayout(win.chat_container, area)
    area.setWidget(win.chat_container)
    area.show()
    win._insert_history_span(0, 2048, 120, 0)
    qapp.processEvents()
    layout.activate()
    initial = layout.sizeHint().height()
    sizes.clear()
    win._split_history_span(0, win._batch_placeholders[0], 1024, 1036)
    assert layout.isEnabled() and layout.count() == 14
    assert sizes and set(sizes) == {(14, initial)}
    assert sorted(win._batch_placeholders) == [0, *range(1024, 1037)]
    assert win._batch_placeholders[1024].y() == layout.contentsMargins().top() + 1024 * 120


@pytest.mark.parametrize("line", ["~~~sVG", "```svg", "``` python", "```sql", "~~~svx"])
def test_stream_chart_scan_matches_full_parser_after_every_chunk(line):
    from plugins.qt_frontend.widgets.card_render_core import _svg_stream_prefix
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    viewer = SimpleNamespace(
        _streaming=True,
        _stream_scan_applicable=lambda _: None,
        _chart_parts=CodeWebViewer._chart_parts,
    )
    viewer._svg_progress = lambda pending: setattr(viewer, "_svg_pending", pending)

    def verify(text):
        blocks = [{"type": "text", "text": text}]
        result, _ = CodeWebViewer._v2_chart_blocks(cast(CodeWebViewer, viewer), blocks, 0)
        expected = _svg_stream_prefix(text)
        assert "".join(item["text"] for item in result) == expected
        assert getattr(viewer, "_svg_pending", 0) == len(text) - len(expected)
        assert blocks[0]["text"] == text

    prefix = "开头 🦊\n" * 100
    verify(prefix)
    for end in range(1, len(line) + 1):
        verify(prefix + line[:end])
    verify(prefix + line + "\n内容\n")
    verify(prefix + line + "\n内容\n" + line[:3])
    verify(prefix)
    verify("x" * len(prefix))
    verify("<svg>" + "x" * (len(prefix) - 5))
    verify("已改写")
    verify("<style>" + "x" * 300)
    viewer._streaming = False
    CodeWebViewer._v2_chart_blocks(cast(CodeWebViewer, viewer), [{"type": "text", "text": "已结束"}], None)
    assert not viewer._svg_pending and not hasattr(viewer, "_chart_free_text")


def test_model_refresh_skips_unchanged_rows_but_recolors_badges(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets import capability_badges, model_list_edit_dialog

    editor = model_list_edit_dialog.ModelListEditorWidget(["sample"])
    qtbot.addWidget(editor)
    row = editor._row_of("sample")
    assert row is not None
    visits = []
    refresh = row.refresh_style

    def record():
        visits.append(True)
        refresh()

    monkeypatch.setattr(row, "refresh_style", record)
    editor.refresh_style()
    assert not visits
    badges = capability_badges.ModelCapabilityBadges({"supports_vision": True})
    qtbot.addWidget(badges)
    label = badges.vision_label
    colors = list(capability_badges.cap_badge_colors())
    colors[2] = "#de1234"
    monkeypatch.setattr(capability_badges, "cap_badge_colors", lambda: tuple(colors))
    monkeypatch.setattr(model_list_edit_dialog, "cap_badge_colors", lambda: tuple(colors))
    editor.refresh_style()
    editor.refresh_style()
    assert visits == [True]
    badges.refresh_style()
    assert badges.vision_label is label and "#de1234" in label.styleSheet()
