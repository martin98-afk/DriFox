"""首次 @、扫描中继续输入、切项目与关闭卡片。"""

import threading

from plugins.qt_frontend.widgets.cards.floating.file_mention_card import FileMentionCard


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


def test_browse_after_scan_only_reads_direct_children(qtbot, monkeypatch, tmp_path):
    from plugins.qt_frontend.widgets.cards.floating import file_mention_card as mention

    visits = []

    class FileList(list):
        def __iter__(self):
            visits.append(threading.current_thread())
            return super().__iter__()

    def entry(rel, kind="file"):
        return dict(type=kind, name=rel.rsplit("/", 1)[-1], relative_path=rel, path=str(tmp_path / rel))

    files = FileList([entry("src", "dir"), entry("docs", "dir"), entry("src/last.py"), entry("src/A.py")])
    files.extend(entry(f"docs/{i}.md") for i in range(2000))
    monkeypatch.setattr(mention, "_scan_tree", lambda *args: (files, {}, set(), False))
    card = FileMentionCard()
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_fetch_session_items", lambda project: [])
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
    card.show_card(str(tmp_path))
    qtbot.waitUntil(lambda: not card._cache_dirty)
    card._enter_dir("src")
    assert [row["name"] for row in card._filtered_items if row["type"] == "file"] == ["A.py", "last.py"]
    assert threading.main_thread() not in visits
    # 单层包含数万个文件时也只为可见行绑定控件，无需每次复制全层字典。
    assert card._filtered_items[1] is card._directories().children["src"][0]
    # 同一目录里替换一个文件，条目数不变，增量刷新仍应失效。
    files.remove(next(item for item in files if item["name"] == "A.py"))
    files.append(entry("src/B.py"))
    card._sort_file_cache()
    card.load_items("")
    assert [row["name"] for row in card._filtered_items if row["type"] == "file"] == ["B.py", "last.py"]
    card.load_items("1999")
    assert card._filtered_items[-1]["relative_path"] == "docs/1999.md"


def test_first_pasted_folder_and_interrupted_scan(qtbot, monkeypatch, tmp_path):
    card = FileMentionCard()
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_fetch_session_items", lambda project: [])
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
    subdir = tmp_path / "Code" / "ui"
    subdir.mkdir(parents=True)
    (subdir / "button.py").touch()
    card.show_card(str(tmp_path), "code/UI/")
    qtbot.waitUntil(lambda: not card._cache_dirty)
    assert card._browse_rel == "Code/ui"
    assert card._filtered_items[-1]["name"] == "button.py"
    card.dismiss()
    card.invalidate_cache()
    card.show_card(str(tmp_path), "Code/")
    card.show_card(str(tmp_path), "")
    qtbot.waitUntil(lambda: not card._cache_dirty)
    assert card._browse_rel == ""
    assert card._filtered_items[-1]["name"] == "Code"


def test_large_workspace_change_rescans_off_thread_and_keeps_folder(qtbot, monkeypatch, tmp_path):
    from plugins.qt_frontend.widgets.cards.floating import file_mention_card as mention

    monkeypatch.setattr(mention, "_SEARCH_BATCH", 2)
    card = FileMentionCard()
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_fetch_session_items", lambda project: [])
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
    folder = tmp_path / "src"
    folder.mkdir()
    (folder / "test.py").touch()
    (tmp_path / "app.py").touch()
    card.show_card(str(tmp_path), "src/")
    qtbot.waitUntil(lambda: not card._cache_dirty)
    assert card._filtered_items[-1]["name"] == "test.py"
    (folder / "test.py").rename(folder / "renamed.py")
    card._on_directory_changed(str(tmp_path))
    card._incr_timer.stop()
    card._do_incremental_update()
    assert card._cache_dirty and card._pending_refresh
    qtbot.waitUntil(lambda: not card._cache_dirty)
    assert card._browse_rel == "src"
    assert card._filtered_items[-1]["name"] == "renamed.py"
    card.dismiss()
    card._do_incremental_update()
    assert card._cache_dirty and not card._scanning


def test_warm_file_index_does_not_read_sessions_on_keystroke(qtbot, monkeypatch, tmp_path):
    card = FileMentionCard()
    qtbot.addWidget(card)
    calls = []
    release = threading.Event()

    def fetch(project):
        calls.append((project, threading.current_thread()))
        if threading.current_thread() is not threading.main_thread():
            release.wait(5)
        return [_session(project)]

    monkeypatch.setattr(card, "_fetch_session_items", fetch)
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
    (tmp_path / "new.py").touch()
    (tmp_path / "new2.py").touch()
    card.ensure_cache(str(tmp_path))
    qtbot.waitUntil(lambda: not card._cache_dirty)
    try:
        card.show_card(str(tmp_path), "old", project="old")
        card.show_card(str(tmp_path), "ne", project="new")
        card.show_card(str(tmp_path), "new", project="new")
        card._flush_pending_filter()
        assert [row["name"] for row in card._filtered_items if row["type"] == "file"] == ["new.py", "new2.py"]
        assert card.select_next()
        assert all(thread is not threading.main_thread() for _, thread in calls)
    finally:
        release.set()
    qtbot.waitUntil(lambda: any(it["type"] == "session" for it in card._filtered_items))
    card._flush_pending_filter()
    assert card._filtered_items[card._selected_index]["name"] == "new2.py"
    assert card._filtered_items[-1]["name"] == "new"
    assert card._session_items_cache == [_session("new")]
    assert len([p for p, _ in calls if p == "new"]) == 1


def test_ttl_keeps_typing_and_confirming_the_current_query(qtbot, monkeypatch, tmp_path):
    card = FileMentionCard()
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_fetch_session_items", lambda project: [])
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
    for name in ("first", "last"):
        (tmp_path / name).touch()
    card.show_card(str(tmp_path), "first")
    qtbot.waitUntil(lambda: not card._cache_dirty)
    card._cache_at -= card._CACHE_TTL_S + 1
    card.show_card(str(tmp_path), "la")
    card.show_card(str(tmp_path), "last")
    with qtbot.waitSignal(card.fileSelected) as chosen:
        card.select_current()
    assert chosen.args == [str(tmp_path / "last")]


def test_new_directory_on_expired_index_does_not_confirm_root(qtbot, monkeypatch, tmp_path):
    card = FileMentionCard()
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_fetch_session_items", lambda project: [])
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
    (tmp_path / "other.py").touch()
    card.show_card(str(tmp_path))
    qtbot.waitUntil(lambda: not card._cache_dirty)
    sub = tmp_path / "New"
    sub.mkdir()
    (sub / "target.py").touch()
    card.invalidate_cache()
    chosen = []
    card.fileSelected.connect(chosen.append)
    card.show_card(str(tmp_path), "new/")
    card.select_current()
    assert not chosen
    qtbot.waitUntil(lambda: not card._cache_dirty)
    card.select_current()
    assert chosen == [str(sub / "target.py")]


def test_warm_workspace_does_not_flash_no_match_before_session_results(qtbot, monkeypatch, tmp_path):
    card = FileMentionCard()
    qtbot.addWidget(card)
    release = threading.Event()

    def fetch(project):
        release.wait(5)
        return []

    monkeypatch.setattr(card, "_fetch_session_items", fetch)
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
    card.ensure_cache(str(tmp_path))
    qtbot.waitUntil(lambda: not card._cache_dirty)
    try:
        card.show_card(str(tmp_path), "needle")
        card._flush_pending_filter()
        assert card._item_widgets[0].item_data["name"] == "正在查找会话…"
    finally:
        release.set()
    qtbot.waitUntil(lambda: card._item_widgets[0].item_data["name"] == "无匹配结果")


def test_root_checks_run_in_scan_thread_and_only_valid_roots_are_watched(qtbot, tmp_path, monkeypatch):
    import os

    card = FileMentionCard()
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_fetch_session_items", lambda project: [])
    first, second, missing = (tmp_path / name for name in ("first", "second", "missing"))
    first.mkdir()
    second.mkdir()
    checks = []
    is_dir = os.path.isdir

    def checked(path):
        if path in (str(first), str(second), str(missing)):
            checks.append((path, threading.current_thread()))
        return is_dir(path)

    monkeypatch.setattr(os.path, "isdir", checked)
    card.show_card(str(first), "", additional_roots=(str(second), str(missing)))
    qtbot.waitUntil(lambda: not card._cache_dirty)
    assert checks and all(thread is not threading.main_thread() for _, thread in checks)
    assert card._watched_dirs == {str(first), str(second)}
    card.show_card(str(second), "")
    qtbot.waitUntil(lambda: not card._cache_dirty)
    assert card._watched_dirs == {str(second)}
