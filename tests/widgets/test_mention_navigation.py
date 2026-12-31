"""@ 候选选中反馈与可见区复用。"""

import pytest

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.cards.floating.file_mention_card import ITEM_HEIGHT, FileMentionCard


@pytest.fixture
def files(qapp, qtbot, monkeypatch, tmp_path):
    card = FileMentionCard()
    qtbot.addWidget(card)
    card.resize(580, 420)
    card.set_root_dir(str(tmp_path))
    card._cache_dirty = False
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
    monkeypatch.setattr(card, "_collect_session_items", lambda: [])
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    card._file_cache = [
        dict(type="file", name=f"model_{i:05}.py", path=f"/src/{i}", relative_path=f"项目/src/model_{i:05}.py")
        for i in range(300)
    ]
    card.show_card(card.root_dir, "mod")
    card._flush_pending_filter()
    qapp.processEvents()
    return card


@pytest.mark.parametrize("compact", [False, True])
def test_filter_and_reopen_keep_first_choice_solid(files, compact, monkeypatch, qtbot):
    card = files
    if compact:
        card.set_completion_budget(300)
    for query in ("mode", "model", "model_"):
        card.show_card(card.root_dir, query)
        card._flush_pending_filter()
        selected = [row for row in card._item_widgets if row._selected]
        assert len(selected) == 1
        row = selected[0]
        assert row.item_data["path"] == "/src/0" and row._hint_label.accessibleName() == "回车选择"
        assert row._selection_level == 1 and not (row._selection_anim and row._selection_anim.state())
    assert card.select_next()
    second = card._item_widgets[card._selected_index]
    second._selection_anim.setCurrentTime(40)
    assert 0 < second._selection_level < 1 and second._hint_label.text()
    mid = second.grab().toImage()
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    assert card.select_prev()
    assert second._selection_level == 0 and not second._hint_label.text()
    assert second.grab().toImage() != mid
    card.dismiss()
    card.show_card(card.root_dir, "model")
    with qtbot.waitSignal(card.fileSelected) as chosen:
        card.select_current()
    assert chosen.args == ["/src/0"]


def test_scroll_buffers_cover_partial_rows_and_avoid_rebinding(files, monkeypatch, qtbot):
    card = files
    area = card._scroll_area
    bar = area.verticalScrollBar()
    bar.setValue(ITEM_HEIGHT * 150)
    binds = []
    bind = card._bind_window

    def track(first):
        binds.append(first)
        bind(first)

    monkeypatch.setattr(card, "_bind_window", track)

    def verify():
        first = bar.value() // ITEM_HEIGHT
        last = (bar.value() + area.viewport().height() - 1) // ITEM_HEIGHT
        for index in range(first, last + 1):
            slot = index - card._window_start
            assert 0 <= slot < len(card._item_widgets)
            row = card._item_widgets[slot]
            assert row.y() == index * ITEM_HEIGHT and row.item_data == card._filtered_items[index]

    for offset in (3, 80, -77, 42, -4):
        bar.setValue(ITEM_HEIGHT * 150 + offset)
        verify()
    assert not binds
    for target in (4, 26, 34, 24, 150, 280, 299, 0):
        bar.setValue(ITEM_HEIGHT * target + 3)
        verify()
    assert card.select_edge(first=False)
    assert card.select_prev()
    verify()
    with qtbot.waitSignal(card.fileSelected) as chosen:
        card.select_current()
    assert chosen.args == ["/src/298"]


@pytest.mark.parametrize("compact", [False, True])
def test_each_arrow_binds_at_most_once(files, compact, qapp, monkeypatch):
    card = files
    if compact:
        card.set_completion_budget(300)
        qapp.processEvents()
    bind = card._bind_window
    calls = []

    def track(first):
        calls.append(first)
        bind(first)

    monkeypatch.setattr(card, "_bind_window", track)
    bar = card._scroll_area.verticalScrollBar()
    for navigate in (card.select_next, card.select_prev):
        for _ in range(56):
            calls.clear()
            assert navigate()
            start = card._selected_index * ITEM_HEIGHT
            assert bar.value() <= start < bar.value() + card._scroll_area.viewport().height()
            assert len(calls) <= 1
