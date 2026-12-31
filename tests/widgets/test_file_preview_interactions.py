"""文件预览中的后台高亮、快速切换与键盘查找。"""

import threading
from importlib import import_module

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor

from drifox_zero.sdk import Animations

preview = import_module("plugins.file-tree.ui.preview")


@pytest.fixture
def page(qtbot, qapp, monkeypatch):
    view = preview.FilePreviewPage()
    qtbot.addWidget(view)
    view.set_colors({"font_family": qapp.font().family(), "accent": QColor("#16809e")})
    view.resize(440, 460)
    monkeypatch.setattr(view, "_refresh_opener_icon", lambda path: None)
    view.show()
    return view


def test_switch_source_discards_pending_lexer(page, monkeypatch, qtbot):
    started = threading.Event()
    release = threading.Event()
    cancelled = threading.Event()
    view = page._code_view
    finished = []
    applied_threads = []
    set_spans = view._highlighter.set_spans

    def apply(*args):
        applied_threads.append(threading.current_thread())
        set_spans(*args)

    monkeypatch.setattr(view._highlighter, "set_spans", apply)
    view.highlight_ready.connect(lambda language, _: finished.append(language))

    def analyze(path, text, is_cancelled):
        if threading.current_thread() is threading.main_thread():
            pytest.fail("词法分析不能占用界面线程")
        if path == "old.py":
            started.set()
            release.wait(timeout=5)
            if is_cancelled():
                cancelled.set()
        return [[(0, 3, "keyword")]], path, ""

    monkeypatch.setattr(preview, "analyze", analyze)
    view.set_source("old.py", "def abc(): pass")
    try:
        qtbot.waitUntil(started.is_set)
        view.set_source("new.py", "def xyz(): pass")
        assert view.toPlainText() == "def xyz(): pass"
    finally:
        release.set()
    qtbot.waitUntil(cancelled.is_set)
    qtbot.waitUntil(lambda: finished == ["new.py"])
    assert view.language_name() == "new.py" and view._highlighter.has_spans()
    assert applied_threads == [threading.main_thread()]
    line = view.document().firstBlock()
    assert line.layout().formats()[0].format.foreground().color() == QColor("#c678dd")
    page.set_colors({"is_dark": False})
    assert line.layout().formats()[0].format.foreground().color() == QColor("#a626a4")


def test_highlight_batches_start_on_visible_line_and_stop_on_edit(page):
    view = page._code_view
    view.setPlainText("def hello(): pass\n" * 3000)
    highlighter = view._highlighter
    highlighter.set_spans([[(0, 3, "keyword")]] * 3000, 1900)
    line = view.document().findBlockByNumber(1900)
    assert line.layout().formats()[0].length == 3
    assert highlighter._batch.isActive()
    view.set_editable(True)
    assert not highlighter._batch.isActive()
    assert not highlighter.has_spans() and not line.layout().formats()


@pytest.mark.parametrize("pool", [None, {}])
def test_local_highlighting_without_background_tasks(page, monkeypatch, qtbot, pool):
    monkeypatch.setattr(preview, "pool_for", lambda *args, **kwargs: pool)
    monkeypatch.setattr(preview, "analyze", lambda path, text: ([[(0, 4, "keyword")]], "Python", ""))
    view = page._code_view
    with qtbot.waitSignal(view.highlight_ready) as result:
        view.set_source("example.py", "pass")
    assert result.args == ["Python", ""]
    assert view.document().firstBlock().layout().formats()[0].length == 4


def test_highlight_failure_keeps_plain_text(page, monkeypatch, qtbot):
    def unavailable(*args, **kwargs):
        raise RuntimeError("后台任务不可用")

    monkeypatch.setattr(preview, "pool_for", unavailable)
    view = page._code_view
    with qtbot.waitSignal(view.highlight_ready) as result:
        view.set_source("example.py", "pass")
    assert result.args == ["", "failed"]
    assert view.toPlainText() == "pass"


def test_edit_save_highlights_latest_code_with_utf16_offsets(page, qtbot, tmp_path):
    pytest.importorskip("pygments")
    path = tmp_path / "demo.py"
    path.write_bytes(b"pass")
    assert page.load(str(path)) and page._enter_edit()
    view = page._code_view
    text = 'name = "🦊"  # fox'
    view.selectAll()
    view.insertPlainText(text)
    assert page.save_current() and path.read_bytes() == text.encode()
    assert not view._highlighter.has_spans()
    with qtbot.waitSignal(view.highlight_ready):
        page._exit_edit()
    assert view._source_text == text
    note = view.document().firstBlock().layout().formats()[-1]
    assert note.start == text.index("#") + 1 and note.length == 5


def test_auto_wrap_only_long_lines_and_respect_manual_choice(page, tmp_path):
    path = tmp_path / "long.log"
    path.write_bytes(b"status=ok " * 4800)
    assert page.load(str(path)) and page.wrap_enabled()
    assert "开" in page._wrap_btn.toolTip()
    short = tmp_path / "rows.log"
    short.write_bytes(b"status=ok\n" * 4800)
    assert page.load(str(short)) and not page.wrap_enabled()
    assert page.load(str(path)) and page.wrap_enabled()
    page.toggle_wrap()
    assert not page.wrap_enabled()
    assert page.load(str(path)) and not page.wrap_enabled()
    page.toggle_wrap()
    assert page.load(str(short)) and page.wrap_enabled()


@pytest.mark.parametrize("wrap", [False, True])
def test_dense_line_tracks_visible_text_and_wraps_around(page, qtbot, tmp_path, wrap):
    path = tmp_path / "long.txt"
    path.write_bytes("🦊 LoG[] 结果 ".encode() * 1400)
    assert page.load(str(path))
    view = page._code_view
    view.set_wrap(wrap)
    page.open_find()
    edit = page._find_bar._edit
    edit.setText("log[]")
    assert len(page._find_ranges) == 1000 and page._find_truncated
    assert view.textCursor().selectionStart() == 3
    assert len(view.extraSelections()) < 128
    qtbot.keyClick(edit, Qt.Key_Up)
    assert page._find_index == 999 and view.textCursor().selectionStart() == 999 * 12 + 3
    assert view.textCursor().selectedText() == "LoG[]"
    assert view.textCursor() in [s.cursor for s in view.extraSelections()]
    scroll = view.verticalScrollBar() if wrap else view.horizontalScrollBar()
    scroll.setValue(scroll.maximum() // 3)
    qtbot.waitUntil(
        lambda: any(view.viewport().rect().intersects(view.cursorRect(s.cursor)) for s in view.extraSelections())
    )
    assert len(view.extraSelections()) < 128
    qtbot.keyClick(edit, Qt.Key_Down)
    assert page._find_index == 0 and view.textCursor().selectionStart() == 3
    assert view.textCursor() in [s.cursor for s in view.extraSelections()]
    page.close_find()
    assert not view.extraSelections()


def test_find_shortcuts_reuse_hits_and_follow_theme(page, qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    path = tmp_path / "many.txt"
    path.write_bytes("🦊 LoG\n".encode() * 1001)
    assert page.load(str(path))
    page.open_find()
    bar = page._find_bar
    view = page._code_view
    edit = bar._edit
    edit.setText("log")
    assert edit.accessibleDescription() == "第 1 项，仅显示前 1000 项"
    assert view.textCursor().selectionStart() == 3
    hits = tuple(page._find_ranges)
    assert len(view.extraSelections()) < 128
    scroll = view.verticalScrollBar()
    scroll.setValue(520)
    visible = view.firstVisibleBlock().blockNumber()
    assert visible in {hit.cursor.blockNumber() for hit in view.extraSelections()}
    for key, index in [(Qt.Key_Up, 999), (Qt.Key_Down, 0), (Qt.Key_Return, 1)]:
        qtbot.keyClick(edit, key)
        assert page._find_ranges[index] is hits[index]
        assert view.textCursor().selectionStart() == 7 * index + 3
        assert view.textCursor().selectedText() == "LoG"
        assert index in {hit.cursor.blockNumber() for hit in view.extraSelections()}
    qtbot.keyClick(edit, Qt.Key_Return, modifier=Qt.ShiftModifier)
    assert page._find_index == 0
    page.set_colors({"accent": QColor("#cc5555"), "is_dark": False})
    selected, other = view.extraSelections()[:2]
    assert selected.format.background().color() == QColor(204, 85, 85, 110)
    assert other.format.background().color() == QColor(204, 85, 85, 45)
    edit.setText("missing")
    assert not bar._next_btn.isEnabled() and not bar._prev_btn.isEnabled()
    assert not view.extraSelections() and edit.accessibleDescription() == "未找到匹配项"
    edit.clear_button.click()
    assert not edit.text() and not edit.accessibleDescription()
    qtbot.keyClick(edit, Qt.Key_Escape)
    assert not bar.isVisible()


def test_find_position_retargets_and_respects_reduced_motion(page, tmp_path, qtbot, monkeypatch):
    path = tmp_path / "demo.txt"
    path.write_bytes(b"one one one one")
    assert page.load(str(path))
    page.open_find()
    edit = page._find_bar._edit
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    edit.setText("one")
    assert edit._progress == 0.25
    qtbot.keyClick(edit, Qt.Key_F3)
    assert edit._progress == 0.5 and not edit._slide.state()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    qtbot.keyClick(edit, Qt.Key_F3)
    edit._slide.setCurrentTime(40)
    halfway = edit._progress
    assert 0.5 < halfway < 0.75
    qtbot.keyClick(edit, Qt.Key_F3, modifier=Qt.ShiftModifier)
    assert edit._slide.startValue() == halfway and edit._slide.endValue() == 0.5
    edit.setText("missing")
    assert edit._progress == 0 and not edit._slide.state()
    edit.setText("one")
    page.close_find()
    assert not edit._slide.state()


def test_multi_line_unwrapped_search_skips_offscreen_columns(page, tmp_path, qtbot):
    path = tmp_path / "long.log"
    path.write_bytes((b"record " * 300 + b"\n") * 6)
    assert page.load(str(path))
    view = page._code_view
    view.set_wrap(False)
    page.open_find()
    page._find_bar._edit.setText("record")
    assert len(view.extraSelections()) < 128

    def first_rows_highlighted():
        rect = view.viewport().rect()
        visible = {s.cursor.blockNumber() for s in view.extraSelections() if rect.intersects(view.cursorRect(s.cursor))}
        return {0, 1, 2}.issubset(visible)

    for fraction in (0.25, 0.75, 0):
        scroll = view.horizontalScrollBar()
        scroll.setValue(int(scroll.maximum() * fraction))
        qtbot.waitUntil(first_rows_highlighted)
        assert len(view.extraSelections()) < 128


def test_replacing_content_then_changing_theme_uses_new_offsets(page, tmp_path, monkeypatch):
    path = tmp_path / "edit.txt"
    path.write_bytes(b"abc\n" * 1500)
    assert page.load(str(path)) and page._enter_edit()
    page.open_find()
    page._find_bar._edit.setText("abc")
    view = page._code_view
    original = page._find_cursor

    def checked_cursor(index):
        assert page._find_ranges[index][1] < view.document().characterCount()
        return original(index)

    monkeypatch.setattr(page, "_find_cursor", checked_cursor)
    view.selectAll()
    view.insertPlainText("🦊 abc")
    page.set_colors({"accent": QColor("#d05030")})
    page._step_find(1)
    assert view.textCursor().selectionStart() == 3
    assert len(view.extraSelections()) == 1


@pytest.mark.parametrize("line_end", ["", "\n"])
def test_wide_log_paints_only_visible_text_and_preserves_selection(page, qtbot, tmp_path, monkeypatch, line_end):
    from PyQt5.QtWidgets import QPlainTextEdit

    path = tmp_path / "long.log"
    text = "🦊 log abc 中文 " * 1600 + line_end
    path.write_bytes(text.encode())
    view = page._code_view
    view.set_wrap(False)
    assert page.load(str(path))
    page.open_find()
    page._find_bar._edit.setText("abc")
    qtbot.keyClick(page._find_bar._edit, Qt.Key.Key_Up)
    assert view.textCursor().selectionStart() == 999 * 14 + 7
    assert view.viewport().rect().intersects(view.cursorRect())
    assert view.toPlainText() == text
    # 与原生绘制对照，检查滚动后文字起点、表情宽度、当前选区和相邻的查找标记。
    original_paint = QPlainTextEdit.paintEvent
    with monkeypatch.context() as native:
        native.setattr(preview._CodeView, "paintEvent", lambda w, e: original_paint(w, e))
        reference = view.viewport().grab().toImage()
    calls = []

    def record_native(widget, event):
        calls.append(widget)
        original_paint(widget, event)

    monkeypatch.setattr(QPlainTextEdit, "paintEvent", record_native)
    frame = view.viewport().grab().toImage()
    assert not calls
    assert frame == reference
    view.set_editable(True)
    view.viewport().grab()
    assert calls == [view]


@pytest.mark.parametrize("suffix", ["\tend", "أهلا", "\nnext", "\n\n"])
def test_wide_log_uses_native_paint_for_complex_layout(page, monkeypatch, suffix):
    from PyQt5.QtWidgets import QPlainTextEdit

    view = page._code_view
    view.set_wrap(False)
    view.setPlainText("x" * 17000 + suffix)
    calls = []
    original = QPlainTextEdit.paintEvent

    def record_native(widget, event):
        calls.append(widget)
        original(widget, event)

    monkeypatch.setattr(QPlainTextEdit, "paintEvent", record_native)
    view.viewport().grab()
    assert calls == [view]
