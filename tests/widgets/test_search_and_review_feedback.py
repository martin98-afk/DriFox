"""筛选的即时状态、异步候选和差异预览回访。"""

import os
from importlib import import_module

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets import file_undo_review
from plugins.qt_frontend.widgets._bounded_caches import _BoundedLRUCache
from plugins.qt_frontend.widgets.choice_list import ChoiceList, ChoiceSearch
from tools.eol_guard import write_text_keep_eol


def test_append_during_filter_preserves_hidden_and_checked_rows(qtbot):
    choices = ChoiceList()
    qtbot.addWidget(choices)
    choices.set_names(["main", "topic"], QIcon(), checked=0)
    assert choices.filter_rows("topic") == 1
    choices.append_names(["dev", "topic/new", "other"], QIcon(), 34)
    assert choices.filter_rows("TOPIC", keep_current=True) == 2
    assert [choices.isRowHidden(i) for i in range(5)] == [True, False, True, False, True]
    assert choices.currentRow() == 1
    assert choices.sizeHintForRow(4) == 34
    assert choices.filter_rows("") == 5
    assert choices.currentItem().data(Qt.UserRole)
    choices.item(3).setText("changed")
    assert choices.filter_rows("topic") == 1
    assert choices.currentRow() == 1


def test_badge_keeps_cursor_and_adapts_to_font(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    field = ChoiceSearch("筛选", None)
    qtbot.addWidget(field)
    field.resize(268, 36)
    field.show()
    field.setText("设计")
    field.set_match_count(1000, 1000)
    margin = field.textMargins().right()
    cursor = field.cursorRect()
    field.set_match_count(0, 1000)
    field._count_anim.setCurrentTime(40)
    assert field.cursorRect() == cursor and field.textMargins().right() == margin
    assert not field.grab().isNull()
    font = field.font()
    font.setPixelSize(28)
    field.setFont(font)
    assert field.textMargins().right() > margin
    field.resize(112, 36)
    assert field.textMargins().right() == 38 and "匹配 0 项" in field.accessibleDescription()
    field.resize(268, 36)
    assert field.textMargins().right() > margin
    field.hide()
    assert not field._count_anim.state()


def test_loaded_search_then_normalized_disk_results(qapp, tmp_path, monkeypatch):
    cards = import_module("plugins.file-tree.ui.cards")
    model = cards.FileTreeModel()
    folder = str(tmp_path / "项目")
    path = str(tmp_path / "项目" / "doc.txt")
    model.set_project(str(tmp_path), [cards._DirEntry("项目", folder, True)])
    model.populate_children(folder, [cards._DirEntry("doc.txt", path, False)])
    proxy = cards.FileTreeFilterProxy()
    proxy.setSourceModel(model)
    with monkeypatch.context() as m:
        m.setattr(proxy, "_path_key", lambda _: pytest.fail("已加载路径不应再次归一化"))
        proxy.set_loaded_matches("d", {path}, {folder})
        assert proxy.index(0, 0, proxy.index(0, 0)).data() == "doc.txt"
        proxy.set_loaded_matches("do", {path}, {folder})
        assert proxy.rowCount() == 1
        proxy.set_loaded_matches("other", set(), set())
        assert proxy.rowCount() == 0
    proxy.set_search_text("doc", [os.path.join(folder, ".", "doc.txt")], [folder])
    assert proxy.index(0, 0, proxy.index(0, 0)).data() == "doc.txt"
    proxy.set_search_text("")
    assert proxy.rowCount() == 1


def test_revisit_checks_both_contents_and_theme(tmp_path, monkeypatch):
    target, backup = tmp_path / "current", tmp_path / "backup"
    write_text_keep_eol(target, "new")
    write_text_keep_eol(backup, "old")
    states = [file_undo_review._file_state(p) for p in (target, backup)]
    cache = _BoundedLRUCache(3)
    calls = []

    def render(current, before, *args, light, **kwargs):
        calls.append((current, before, light))
        return f"{current}-{before}-{light}"

    monkeypatch.setattr(file_undo_review, "generate_diff_html", render)

    def visit(light=True):
        return file_undo_review._build_preview(target, backup, *states, light, cache)

    assert visit() == visit() == "new-old-True" and len(calls) == 1
    assert visit(False) == "new-old-False"
    for path, state in zip((target, backup), states):
        write_text_keep_eol(path, "alt")
        os.utime(path, ns=(state[1], state[1]))
        # 排队中的旧请求必须失效，重新选择文件时会获取新快照。
        if file_undo_review._file_state(path) != state:
            with pytest.raises(OSError):
                visit()
        states = [file_undo_review._file_state(p) for p in (target, backup)]
        visit()
    assert len(cache) == 3 and calls[-2:] == [("alt", "old", True), ("alt", "alt", True)]
    write_text_keep_eol(backup, "changed")
    with pytest.raises(OSError):
        visit()


def test_preview_motion_only_during_visible_wait(qtbot, monkeypatch):
    notice = file_undo_review._PreviewNotice(None)
    qtbot.addWidget(notice)
    notice.resize(240, 110)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    notice.set_busy(True)
    assert not notice._clock.running
    notice.show()
    assert notice._clock.active and notice._clock.running
    assert not notice.grab().isNull()
    notice.hide()
    assert not notice._clock.running
    notice.show()
    notice.set_busy(False)
    assert not notice._clock.running
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    notice.set_busy(True)
    assert not notice._clock.running
