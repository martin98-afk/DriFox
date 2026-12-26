"""首次 @、扫描中继续输入、切项目与关闭卡片。"""

import threading

from app.widgets.cards.floating.file_mention_card import FileMentionCard


def _session(project):
    return {
        "type": "session",
        "session_id": project,
        "path": "session://" + project,
        "relative_path": project,
        "name": project,
        "description": "",
    }


def test_cold_mention_keeps_latest_query_off_ui_thread(qtbot, tmp_path, monkeypatch):
    card = FileMentionCard()
    qtbot.addWidget(card)
    calls = []

    def fetch(project):
        calls.append((project, threading.current_thread()))
        return [_session("whatever"), _session("needle")]

    monkeypatch.setattr(card, "_fetch_session_items", fetch)
    card.show_card(str(tmp_path), "wh", project="workspace")
    card.show_card(str(tmp_path), "needle", project="workspace")
    assert not calls
    assert card._indicator.isVisible() and card._scroll_area.isHidden()
    assert card._indicator._clock.running
    qtbot.waitUntil(lambda: not card._cache_dirty)
    assert not card._indicator._clock.running and card._scroll_area.isVisible()
    assert len(calls) == 1 and calls[0][1] is not threading.main_thread()
    assert card._current_query == "needle"
    assert [row["session_id"] for row in card._filtered_items if row.get("type") == "session"] == ["needle"]


def test_cold_mention_dismiss_does_not_reopen_on_completion(qtbot, tmp_path, monkeypatch):
    card = FileMentionCard()
    qtbot.addWidget(card)
    release = threading.Event()
    started = threading.Event()

    def fetch(project):
        started.set()
        release.wait(5)
        return [_session("fox")]

    monkeypatch.setattr(card, "_fetch_session_items", fetch)
    card.show_card(str(tmp_path), "fox")
    try:
        qtbot.waitUntil(started.is_set)
        card.dismiss()
    finally:
        release.set()
    qtbot.waitUntil(lambda: not card._scanning)
    assert not card.is_card_visible and not card.isVisible()
    assert card._current_query == ""


def test_cold_mention_rejects_late_workspace_results(qtbot, tmp_path, monkeypatch):
    card = FileMentionCard()
    qtbot.addWidget(card)
    first, second = tmp_path / "old", tmp_path / "new"
    first.mkdir()
    second.mkdir()
    (first / "old.txt").touch()
    (second / "new.txt").touch()
    started = threading.Event()
    release = threading.Event()

    def fetch(project):
        if project == "old" and threading.current_thread() is not threading.main_thread():
            started.set()
            release.wait(5)
        return [_session(project)]

    monkeypatch.setattr(card, "_fetch_session_items", fetch)
    card.show_card(str(first), project="old")
    try:
        qtbot.waitUntil(started.is_set, timeout=1500)
        card.show_card(str(second), project="new")
    finally:
        release.set()
    qtbot.waitUntil(lambda: not card._cache_dirty)
    assert [item["name"] for item in card._file_cache] == ["new.txt"]
    assert card._session_items_cache == [_session("new")]


def test_change_root_clears_previous_keyboard_target_and_recovers(qtbot, tmp_path, monkeypatch):
    card = FileMentionCard()
    qtbot.addWidget(card)
    chosen = []
    card.fileSelected.connect(chosen.append)
    monkeypatch.setattr(card, "_fetch_session_items", lambda project: [])
    (tmp_path / "old.py").touch()
    card.show_card(str(tmp_path), "old.py")
    qtbot.waitUntil(lambda: not card._cache_dirty)
    assert card._filtered_items[card._selected_index]["name"] == "old.py"
    new = tmp_path / "missing"
    card.show_card(str(new), "new.py")
    card.select_current()
    assert not chosen and not card.filtered_count
    qtbot.waitUntil(lambda: card._indicator.isHidden())
    assert not card._indicator._clock.running
    assert card._filtered_items[0]["type"] == "empty_hint"
    new.mkdir()
    (new / "new.py").touch()
    card.show_card(str(new), "new.py")
    qtbot.waitUntil(lambda: not card._cache_dirty)
    card.select_current()
    assert chosen == [str(new / "new.py")]
