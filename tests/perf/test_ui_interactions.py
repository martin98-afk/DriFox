"""Qt 离屏交互耗时。只计同步处理，事件泵与延迟删除放在每次计时之后。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtGui import QTextCursor
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from tests.widgets.test_workbench_tab_drag import _make_panel

pytestmark = pytest.mark.perf


def _sample(name, action, qapp, rounds=40):
    samples = []
    for _ in range(rounds + 5):
        start = perf_counter_ns()
        action()
        samples.append((perf_counter_ns() - start) / 1e6)
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    times = sorted(samples[5:])
    print(f"{name}  P50 {median(times):.3f} ms  P95 {times[round(0.95 * (rounds - 1))]:.3f} ms")


@pytest.mark.parametrize("kind", ["command", "file"])
def test_long_draft_edit(qapp, qtbot, kind):
    editor = SendableTextEdit()
    qtbot.addWidget(editor)
    editor.resize(640, 50)
    editor.show()
    if kind == "command":
        editor.setPlainText("/cmd 参数\n" + "正文🚀\n" * 5000)
    else:
        editor.insert_file_mention("img.png")
        editor.insertPlainText("内容 abcdefghijklmnopqrstuv line\n" * 5000)
    editor.moveCursor(QTextCursor.End)
    qapp.processEvents()
    before = editor.toPlainText()
    _sample(kind, lambda: editor.insertPlainText("好"), qapp)
    assert editor.toPlainText() == before + "好" * 45


def test_workbench_tab_changes(qapp, qtbot):
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    host.resize(800, 500)
    panel.setGeometry(0, 0, 750, 400)
    host.show()
    for i in range(37):
        panel.open_card_tab(str(i), str(i), QWidget())
    qapp.processEvents()
    original = panel._tab_buttons[0]

    def reorder():
        panel._reorder_tab("a", 39 if panel._tab_ids[0] == "a" else 0)

    def toggle():
        page = QWidget()
        panel.open_card_tab("extra", "新页签", page)
        panel.close_card_tab("extra")
        page.deleteLater()

    _sample("40 页签排序", reorder, qapp, rounds=30)
    _sample("新增并关闭一页", toggle, qapp, rounds=30)
    assert len(panel._tab_buttons) == 40
    assert panel._tab_buttons[-1] is original


def test_composer_glow_during_resize(qapp, qtbot):
    """连续改宽时测整层绘制，包含 Qt 抓图开销。可用 QT_SCALE_FACTOR=2 复测高分屏。"""
    from plugins.qt_frontend.widgets.bottom_input_area import InputGlowUnderlay

    glow = InputGlowUnderlay()
    qtbot.addWidget(glow)
    glow.set_glow(42, 4, 30, 8)
    width = 1080

    def resize_and_paint():
        nonlocal width
        width = 1080 + (width - 1079) % 20
        glow.resize(width, 140)
        glow.set_pill_geometry(12, 12, width - 24, 116)
        glow.grab()

    _sample("输入框改宽绘制", resize_and_paint, qapp, rounds=80)
    assert not glow.grab().isNull()


def test_large_draft_with_listener(qapp, qtbot):
    editor = SendableTextEdit()
    qtbot.addWidget(editor)
    editor.resize(640, 50)
    editor.show()
    drafts = {}
    editor.draftTextChanged.connect(lambda text: drafts.update(current=text))
    editor.setPlainText(("中文日志🥕 0123456789 abcdefghijklmnopqrstuvwxyz" * 2 + "\n") * 5000)
    editor.moveCursor(QTextCursor.End)
    qapp.processEvents()
    _sample("长草稿同步", lambda: editor.insertPlainText("字"), qapp)
    assert drafts["current"] == editor.toPlainText()


def test_preview_scrub(qapp, qtbot):
    from plugins.qt_frontend.widgets.edge_navigator import EdgeNavigator

    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.resize(700, 540)
    viewport.show()
    edge = EdgeNavigator(viewport)
    edge.set_items([dict(key=str(i), title=f"问题 {i}", excerpt=f"第 {i} 个回答。" * 100) for i in range(80)])
    edge.expand(keyboard=True)
    edge.anim.setCurrentTime(edge.anim.duration())
    qapp.processEvents()
    rows = iter([1, 2, 3, 4, 5] * 9)
    _sample("往返预览五条长回复", lambda: edge.select(next(rows)), qapp)
    assert edge.preview.title == "问题 5"


def test_model_editor_batches(qtbot):
    from plugins.qt_frontend.widgets.model_list_edit_dialog import ModelListEditorWidget

    models = [f"model-{i}" for i in range(240)]
    editor = ModelListEditorWidget(models)
    qtbot.addWidget(editor)
    durations = []
    start = perf_counter_ns()
    while editor._pending_rows:
        t = perf_counter_ns()
        editor._build_rows_batch()
        durations.append((perf_counter_ns() - t) / 1e6)
    total = (perf_counter_ns() - start) / 1e6
    t = perf_counter_ns()
    editor._batch_set_enabled(models, False)
    print(f"建行总计 {total:.1f} ms  最慢批次 {max(durations):.1f} ms  批量停用 {(perf_counter_ns() - t) / 1e6:.1f} ms")
    assert editor.get_disabled_models() == models


def test_combo_bulk_add(qapp, qtbot):
    from plugins.qt_frontend.widgets.searchable_editable_combobox import SearchableEditableComboBox

    combo = SearchableEditableComboBox()
    qtbot.addWidget(combo)
    names = [f"模型-{i}" for i in range(1000)]

    def reload_items():
        combo.clear()
        combo.addItems(names)

    _sample("重载 1000 个候选", reload_items, qapp, rounds=10)
    assert combo.count() == combo.completer().model().rowCount() == 1000
