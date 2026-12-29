"""设置搜索使用真实的变高行、滚动条与当前项，选中项和回车目标必须一致。"""

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtWidgets import QPushButton

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.cards.settings.setting_results import Highlight, SettingResults
from plugins.qt_frontend.widgets.cards.settings.setting_search import Setting


@pytest.fixture
def results(qtbot, qapp):
    view = SettingResults(None)
    qtbot.addWidget(view)
    view.resize(168, 454)
    items = [
        Setting("plugins", ("插件设置", f"工具组{i // 20}", "权限" if i % 2 else "配置管理与消息策略", f"选项{i}"))
        for i in range(6000)
    ]
    view.show()
    view.replace(items, "选项")
    qapp.processEvents()
    return view, items


def _check_choice(view, expected):
    index = view.currentIndex()
    assert index.data(Qt.UserRole) == expected
    assert index.data(Qt.AccessibleTextRole) == " › ".join(expected.path)
    assert view.viewport().rect().contains(view.visualRect(index))
    assert view.indexAt(view.visualRect(index).center()) == index


def test_wrap_loading_and_refresh_keep_current_visible(results, qapp, qtbot):
    view, items = results
    _check_choice(view, items[0])
    for step, expected in ((-1, items[-1]), (1, items[0]), (-1, items[-1])):
        assert view.move_result(step) == expected
        qapp.processEvents()
        _check_choice(view, expected)
        assert view.model().rowCount() < 100
        assert view._mark_y is None
    # 从末尾向前连按，跨过两个尚未加载的批次。
    for offset in range(2, 110):
        view.move_result(-1)
        if offset % 3 == 0:
            qapp.processEvents()
        _check_choice(view, items[-offset])
    assert view.model().rowCount() < 200
    view.replace(items[1:], "选项")
    qapp.processEvents()
    _check_choice(view, items[-109])
    assert view.model().rowCount() < 100
    chosen = []
    view.chosen.connect(chosen.append)
    qtbot.mouseClick(view.viewport(), Qt.LeftButton, pos=view.visualRect(view.currentIndex()).center())
    assert chosen == [items[-109]]
    view.replace(items[1:], "新查询")
    _check_choice(view, items[1])
    view.replace([])
    assert view.move_result(-1) is None and not view.currentIndex().isValid()


def test_scroll_back_preserves_first_visible_row(results, qapp):
    view, items = results
    view.move_result(-1)
    qapp.processEvents()
    bar = view.verticalScrollBar()
    bar.setValue(0)
    point = QPoint(12, 4)
    first = view.indexAt(point).data(Qt.UserRole)
    qapp.processEvents()
    assert bar.value() > 0
    assert view.indexAt(point).data(Qt.UserRole) == first
    assert view.currentIndex().data(Qt.UserRole) == items[-1]
    bar.setValue(0)
    view.replace(items[:20], "工具组0")
    qapp.processEvents()
    _check_choice(view, items[0])
    assert bar.value() == 0


def test_mark_interrupt_and_row_measurements(results, monkeypatch, qapp):
    view, items = results
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    origin = view.visualRect(view.currentIndex())
    view.move_result(1)
    view._slide.setCurrentTime(40)
    middle = view._mark_y
    assert origin.center().y() < middle < view.visualRect(view.currentIndex()).center().y()
    view.move_result(-1)
    assert view._mark_y == middle
    view.resize(342, 454)
    qapp.processEvents()
    assert view._mark_y is None and not view._slide.state()
    assert view.visualRect(view.currentIndex()).height() < origin.height()
    wide = view.visualRect(view.currentIndex()).height()
    font = view.font()
    font.setPixelSize(28)
    view.setFont(font)
    qapp.processEvents()
    assert view.visualRect(view.currentIndex()).height() > wide
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    view.move_result(1)
    assert not view._slide.state() and view._mark_y is None
    _check_choice(view, items[1])


@pytest.mark.parametrize("motion", [False, True])
def test_highlight_tracks_size_and_releases_without_input(qtbot, monkeypatch, motion):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: motion)
    target = QPushButton("试连")
    qtbot.addWidget(target)
    target.show()
    marker = Highlight(target)
    target.resize(205, 48)
    assert marker.geometry() == target.rect()
    assert marker.testAttribute(Qt.WA_TransparentForMouseEvents)
    marker._dismiss()
    if motion:
        marker._fade.setCurrentTime(Animations.EXIT_MS // 2)
        assert 0 < marker._strength < 1 and not marker.grab().isNull()
        marker._fade.setCurrentTime(Animations.EXIT_MS)
    else:
        assert not hasattr(marker, "_fade")
    qtbot.waitUntil(lambda: sip.isdeleted(marker))


def test_new_query_restores_first_result_when_items_match(results, qapp):
    view, items = results
    bar = view.verticalScrollBar()
    bar.setValue(720)
    view.replace(items, "选项")
    assert bar.value() == 720
    view.replace(items, "选项 新")
    qapp.processEvents()
    assert bar.value() == 0
    _check_choice(view, items[0])


def test_new_filter_reveals_unchanged_choice_without_disturbing_append(qtbot, qapp):
    from plugins.qt_frontend.widgets.choice_list import ChoiceList

    view = ChoiceList()
    qtbot.addWidget(view)
    view.resize(180, 160)
    view.addItems([f"选项{i}" for i in range(80)])
    view.show()
    view.filter_rows("选")
    qapp.processEvents()
    bar = view.verticalScrollBar()
    bar.setValue(520)
    view.addItem("选项80")
    view.filter_rows("选", keep_current=True)
    assert bar.value() == 520
    view.filter_rows("选项")
    assert view.currentRow() == 0
    assert view.viewport().rect().contains(view.visualRect(view.currentIndex()))
