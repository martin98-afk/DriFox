"""流式更新与直接构造表格必须呈现完全相同的像素和布局。"""

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QLabel

from plugins.qt_frontend.widgets import markdown_block_viewer as viewer


def _cell(table, row, column):
    item = table._grid.itemAtPosition(row, column)
    assert item is not None
    cell = item.widget()
    assert cell is not None
    return cell


def _render(qapp, width, *tables):
    # 两张表先一起完成布局和窗口激活，再在同一帧抓图。中途不派发其他测试留下的定时事件。
    for table in tables:
        table.ensurePolished()
        table.resize(width, table.heightForWidth(width))
        table.show()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    for table in tables:
        table.resize(width, table.heightForWidth(width))
    qapp.processEvents()
    return [table.grab().toImage() for table in tables]


@pytest.mark.parametrize("with_header", [True, False])
@pytest.mark.parametrize("light", [True, False])
def test_incremental_grid_matches_rebuild(qapp, qtbot, monkeypatch, with_header, light):
    monkeypatch.setattr(viewer, "_is_light_theme", lambda: light)
    header = ["名称", "值", "补充说明"] if with_header else []
    rows = [["甲", "1", "说明"], ["乙", "<b>第二行</b>"], ["丙", "3", "🌿"]]
    table = viewer.TableBlockWidget(header, rows)
    qtbot.addWidget(table)
    _render(qapp, 495, table)
    first = _cell(table, int(with_header), 0)
    longer = [*rows, ["丁", "4", "长文本自动换行" * 8]]
    edited = [*longer[:-1], ["丁", "<i>新值</i>", "A &amp; B"], ["戊", "5"]]
    cases = [
        (header, longer, 495),
        (header, edited, 390),
        (header, edited[:2], 430),
        (header, [*rows, ["更多", "1", "2", "多一列"]], 490),
        (["重新排版", "值"], [["一", "二"]], 360),
        ([], [], 370),
        (header, rows, 450),
    ]
    for n, (head, body, width) in enumerate(cases):
        table.update_content({"header": head, "rows": body})
        if n < 3:
            assert _cell(table, int(with_header), 0) is first
        reference = viewer.TableBlockWidget(head, body)
        qtbot.addWidget(reference)
        actual, expected = _render(qapp, width, table, reference)
        assert len(table.findChildren(QLabel)) == reference._grid.count()
        assert table.sizeHint() == reference.sizeHint()
        assert actual == expected, n
        reference.hide()


def test_table_handles_theme_font_and_caller_edits(qapp, qtbot, monkeypatch):
    header = ["第一列", "第二列"]
    rows = [["第一行", "2"], ["第二行", "3"]]
    table = viewer.TableBlockWidget(header, rows)
    qtbot.addWidget(table)
    _render(qapp, 490, table)
    rows[0][1] = "原地改写"
    table.update_content({"header": header, "rows": rows})
    label = _cell(table, 1, 1).findChild(QLabel)
    assert label is not None and label.text() == "原地改写"
    monkeypatch.setattr(viewer, "scale_font_size", lambda _: 19)
    theme = {**viewer._qt_theme(), "row_header": "#124455", "border": "#628994"}
    monkeypatch.setattr(viewer, "_qt_theme", lambda: theme)
    rows.append(["追加", "4"])
    table.update_content({"header": header, "rows": rows})
    reference = viewer.TableBlockWidget(header, rows)
    qtbot.addWidget(reference)
    actual, expected = _render(qapp, 490, table, reference)
    assert actual == expected


def test_unchanged_table_reacts_to_theme_and_font(qapp, qtbot, monkeypatch):
    header = ["名称", "值"]
    rows = [["一", "二"]]
    table = viewer.TableBlockWidget(header, rows)
    qtbot.addWidget(table)
    (before,) = _render(qapp, 360, table)
    first = _cell(table, 1, 0)
    table.update_content({"header": header, "rows": rows})
    assert _cell(table, 1, 0) is first

    theme = {**viewer._qt_theme(), "border": "#23945c", "row_header": "#315881"}
    monkeypatch.setattr(viewer, "_qt_theme", lambda: theme)
    monkeypatch.setattr(viewer, "scale_font_size", lambda _: 20)
    table.update_content({"header": header, "rows": rows})
    reference = viewer.TableBlockWidget(header, rows)
    qtbot.addWidget(reference)
    actual, expected = _render(qapp, 360, table, reference)
    assert actual != before
    assert actual == expected
    assert table.heightForWidth(360) == reference.heightForWidth(360)


def test_empty_last_row_always_has_visible_column_divider(qapp, qtbot, monkeypatch):
    from PyQt5.QtGui import QColor

    theme = {**viewer._qt_theme(), "border": "#238e56"}
    monkeypatch.setattr(viewer, "_qt_theme", lambda: theme)
    table = viewer.TableBlockWidget(["名称", "值"], [["", ""], ["x", "y"]])
    qtbot.addWidget(table)
    _render(qapp, 420, table)
    for width, rows in [(360, [["", ""]]), (395, [["一", "二"]]), (374, [["", ""]])]:
        table.update_content({"header": ["名称", "值"], "rows": rows})
        (actual,) = _render(qapp, width, table)
        bounds = _cell(table, 1, 0).geometry()
        ratio = actual.devicePixelRatio()
        x = int((bounds.right() + 0.5) * ratio)
        for y in range(bounds.top(), bounds.bottom() + 1):
            assert actual.pixelColor(x, int((y + 0.5) * ratio)) == QColor(theme["border"])
