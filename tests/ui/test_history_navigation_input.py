"""历史插件的点击、撤销和消息定位，使用完整 Qt 窗口和临时历史库。"""

from threading import Event, get_ident

import pytest

from plugins.qt_frontend.capabilities.history_core import _session_manage
from tests.ui.test_history_first_paint import _make_messages, _reset_to_empty_session, _seed_history

pytestmark = pytest.mark.ui


@pytest.mark.parametrize("cancel", ["current", "new", "replace", "none", "rename", "archive"])
def test_delayed_selection_does_not_take_over(ui_app, qtbot, monkeypatch, cancel):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    history = chat.history_manager
    original = chat._current_session_id
    draft_key = chat._input_draft_key(original)
    target = _seed_history(chat, _make_messages(120, False), "nav-" + cancel)
    replacement = _seed_history(chat, _make_messages(3, False), "short-" + cancel)
    if cancel != "replace":
        history.peek_session_record(target)["messages"] = []
    main = get_ident()
    read = history.get_session_by_session_id
    calls, jumps = [], []
    entered, release = Event(), Event()

    def delayed(sid, **kwargs):
        if sid == target:
            calls.append(get_ident())
            if calls[-1] != main:
                entered.set()
                assert release.wait(10)
        return read(sid, **kwargs)

    monkeypatch.setattr(history, "get_session_by_session_id", delayed)
    monkeypatch.setattr(chat, "_jump_to_history_message", lambda mid: jumps.append((chat._current_session_id, mid)))
    manage = _session_manage(chat)
    request = manage["request_select"]
    try:
        assert request(target, message_id="first")
        qtbot.waitUntil(entered.is_set)
        pending = chat._pending_history_load
        assert request(target, message_id="hit")
        assert chat._pending_history_load is pending
        assert chat._current_session_id == original
        chat.input_area.setPlainText("保留正在输入的草稿")
        if cancel == "current":
            assert request(original)
        elif cancel == "new":
            chat._create_new_session()
        elif cancel == "replace":
            assert request(replacement)
            qtbot.waitUntil(lambda: chat._current_session_id == replacement)
        elif cancel == "rename":
            history.peek_session_record(target)["title"] = "新的标题"
        elif cancel == "archive":
            monkeypatch.setattr(history, "is_archiving", lambda sid: sid == target)
        expected = chat._current_session_id
        with qtbot.waitSignal(chat._history_load_ready, timeout=8000):
            release.set()
        if cancel == "rename":
            qtbot.waitUntil(lambda: chat._displayed_session_id == target)
            assert chat.session_manager.get_current_session().name == "新的标题"
        assert len(calls) == (2 if cancel == "rename" else 1) and main not in calls
        assert chat._pending_history_load is None
        if cancel in ("none", "rename"):
            assert chat._displayed_session_id == target
            assert len(chat._message_batch) == 240
            assert jumps == [(target, "hit")]
            assert not chat.input_area.toPlainText()
            assert chat._input_draft_texts.get(draft_key) == "保留正在输入的草稿"
        else:
            assert chat._current_session_id == expected != target and not jumps
            if cancel == "current":
                assert chat.input_area.toPlainText() == "保留正在输入的草稿"
    finally:
        release.set()
        chat.input_area.clear()
        chat._input_draft_texts.pop(draft_key, None)
        _reset_to_empty_session(chat)
        for sid in (target, replacement):
            history.delete_history_by_id(sid, missing_ok=True)


@pytest.mark.parametrize("cancel", [True, False])
def test_member_and_context_switch_share_delayed_read(ui_app, qtbot, monkeypatch, cancel):
    chat, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    original = chat._current_session_id
    target = _seed_history(chat, _make_messages(120, False), "member-navigation")
    history = chat.history_manager
    history.peek_session_record(target)["messages"] = []
    read = history.get_session_by_session_id
    main = get_ident()
    calls, opened = [], []
    entered, release = Event(), Event()

    def delayed(sid, **kwargs):
        if sid == target:
            calls.append(get_ident())
            if calls[-1] != main:
                entered.set()
                assert release.wait(10)
        return read(sid, **kwargs)

    monkeypatch.setattr(history, "get_session_by_session_id", delayed)
    monkeypatch.setattr(tm._activity_strip, "session_at", lambda index: target)
    monkeypatch.setattr(tm, "_show_active_history", lambda: opened.append(chat._displayed_session_id))
    try:
        tm._select_team_member(target)
        qtbot.waitUntil(entered.is_set)
        pending = chat._pending_history_load
        tm._on_tab_switch_session_requested(0)
        assert chat._pending_history_load is pending
        assert chat._current_session_id == original and not opened
        if cancel:
            tm._select_team_member(original)
        with qtbot.waitSignal(chat._history_load_ready, timeout=8000):
            release.set()
        assert len(calls) == 1 and main not in calls
        assert opened == ([] if cancel else [target])
        assert chat._current_session_id == (original if cancel else target)
    finally:
        release.set()
        _reset_to_empty_session(chat)
        history.delete_history_by_id(target, missing_ok=True)


@pytest.mark.parametrize("action", ["select", "branch", "cancel_branch"])
def test_navigation_outside_recent_list(ui_app, qtbot, monkeypatch, action):
    chat, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    original = chat._current_session_id
    target = _seed_history(chat, _make_messages(120, False), "outside-" + action)
    history = chat.history_manager
    with history._history_lock:
        history._history_sessions = [r for r in history._history_sessions if r["session_id"] != target]
    assert history.peek_session_record(target) is None

    read = history.get_session_by_session_id
    entered, release = Event(), Event()
    main = get_ident()
    calls, branches = [], []

    def delayed(sid, **kwargs):
        if sid == target:
            calls.append(get_ident())
            if calls[-1] != main:
                entered.set()
                assert release.wait(10)
        return read(sid, **kwargs)

    def branch(view, *, branch):
        assert branch and view is chat
        branches.append(view._displayed_session_id)

    monkeypatch.setattr(history, "get_session_by_session_id", delayed)
    monkeypatch.setattr(tm._activity_strip, "session_at", lambda index: target)
    monkeypatch.setattr(tm, "spawn_tab", branch)
    request = _session_manage(chat)["request_select"]
    try:
        assert chat._resolve_session_project_fallback(target, "其它") == "UI测试项目"
        if action == "select":
            assert request(target)
        else:
            tm._on_tab_branch_requested(0)
        qtbot.waitUntil(entered.is_set)
        assert chat._current_session_id == original and not branches
        if action == "cancel_branch":
            assert request(original)
        with qtbot.waitSignal(chat._history_load_ready, timeout=8000):
            release.set()
        assert len(calls) == 1 and main not in calls
        assert chat._current_session_id == (original if action == "cancel_branch" else target)
        assert branches == ([target] if action == "branch" else [])
    finally:
        release.set()
        _reset_to_empty_session(chat)
        history.delete_history_by_id(target, missing_ok=True)


def test_cached_large_legacy_questions_are_prepared_off_thread(ui_app, qtbot, monkeypatch):
    from plugins.qt_frontend.widgets import question_edge_navigator as nav

    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    original = chat._current_session_id
    messages = _make_messages(20, False)
    messages[0]["content"] = "长提问" * 100000
    target = _seed_history(chat, messages, "bulk-legacy-question")
    chat.history_manager.peek_session_record(target)["messages"] = messages
    main = get_ident()
    calls = []
    identify = nav.question_identity

    def track(message):
        if len(message["content"]) >= 300000:
            calls.append(get_ident())
        return identify(message)

    monkeypatch.setattr(nav, "question_identity", track)
    try:
        assert _session_manage(chat)["request_select"](target)
        assert chat._current_session_id == original
        qtbot.waitUntil(lambda: chat._displayed_session_id == target, timeout=10000)
        assert len(calls) == 1 and main not in calls
        assert chat._question_batch_index is chat._prepared_history.batch_index
        assert len(chat._question_edge.rows) == 20
        assert chat._user_prefix_cache[-1] == 20
    finally:
        _reset_to_empty_session(chat)
        chat.history_manager.delete_history_by_id(target, missing_ok=True)


def test_sync_select_reuses_restored_history(ui_app, qtbot):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    target = _seed_history(chat, _make_messages(120, False), "sync-navigation")
    try:
        _session_manage(chat)["select"](target)
        assert chat._displayed_session_id == target
        assert chat._prepared_history.matches(chat.session_manager.get_current_session())
        assert len(chat._message_batch) == 240
    finally:
        _reset_to_empty_session(chat)
        chat.history_manager.delete_history_by_id(target, missing_ok=True)


def test_restored_chat_can_return_immediately_in_narrow_window(ui_app, qtbot):
    """用窗口实际命中目标点击返回，防止底部通知覆盖侧栏按钮。"""
    from pathlib import Path

    from PyQt5.QtCore import QPoint, Qt

    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.qt_frontend.widgets.servo_view import ServoView

    chat, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    plugin = "history-manager"
    loaded = registry.is_loaded(plugin)
    size, widths = tm.size(), tm._splitter.sizes()
    title = "恢复后不用等待通知消失就能点返回全部聊天"
    sid = _seed_history(chat, [{"role": "user", "content": "归档预览检索样例"}], title)
    try:
        assert registry.ensure_plugin_loaded(plugin, Path(__file__).resolve().parents[2] / "plugins" / plugin)
        tm._update_shared_launcher()
        tm.resize(720, 580)
        tm._splitter.setSizes([338, 378, 0])
        page = tm._tab_panel._history_page
        qtbot.waitUntil(lambda: page._ready and page.isVisible() and page._frame_received, timeout=15000)
        view = page.findChild(ServoView)

        def evaluate(script):
            result = []
            view.runJavaScript(script, result.append)
            qtbot.waitUntil(lambda: bool(result), timeout=2000)
            return result[0]

        assert chat._archive_session_by_id(sid)
        qtbot.waitUntil(lambda: any(r.get("title") == title for r in chat.history_manager.get_archived_sessions()))
        evaluate("filterProject('UI测试项目')")
        qtbot.waitUntil(lambda: evaluate("state.filter") == "UI测试项目")
        evaluate("document.querySelector('.archive-link').click()")
        qtbot.waitUntil(lambda: evaluate("state.tab") == "archived")
        assert evaluate("host.querySelector('.archived')?._item.title") == title
        assert evaluate("host.querySelector('.label .reset-filter')?.innerText") == "UI测试项目"
        evaluate("filterProject('其他项目')")
        qtbot.waitUntil(lambda: evaluate("host.querySelector('.empty-message')?.innerText") == "此项目暂无归档会话")
        evaluate("host.querySelector('.label .reset-filter').click()")
        qtbot.waitUntil(lambda: bool(evaluate("state.filter === state.filterAll")))
        page.open_search()
        qtbot.waitUntil(lambda: bool(evaluate("searchTop !== null")))
        evaluate("search.input.value = '归档预览检索样例'; search.input.dispatchEvent(new Event('input'))")
        assert evaluate("host.querySelector('.archived')?._item.title") == title
        evaluate("document.querySelector('[title=恢复会话]').click()")
        qtbot.waitUntil(lambda: bool(evaluate("document.querySelector('.archive-link').innerText.includes('已恢复')")))
        qtbot.wait(240)  # 旧提示条此时仍覆盖返回按钮
        x, y = evaluate("""(() => {
            const rect = document.querySelector('.archive-link').getBoundingClientRect();
            return [rect.left + rect.width / 2, rect.top + rect.height / 2];
        })()""")
        pos = QPoint(int(x), int(y))
        target = tm.childAt(view.mapTo(tm, pos))
        assert target is view
        qtbot.mouseClick(target, Qt.LeftButton, pos=pos)
        qtbot.waitUntil(lambda: page._tab == "history")
        assert chat.history_manager.get_session_by_session_id(sid)
    finally:
        tm.resize(size)
        tm._splitter.setSizes(widths)
        chat.history_manager.delete_history_by_id(sid, missing_ok=True)
        if not loaded:
            registry.unload_plugin(plugin)


def test_narrow_notice_leaves_composer_clickable(ui_app, qtbot):
    from PyQt5.QtCore import Qt

    from plugins.qt_frontend.qt.info_bar import InfoBar, InfoBarPosition

    chat, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    size, widths = tm.size(), tm._splitter.sizes()
    notices = []
    try:
        tm.resize(720, 580)
        tm._splitter.setSizes([314, 402, 0])
        qtbot.waitUntil(chat.current_model_btn.isVisible)
        for text in ("已加入团队", "已保存模板", "已离开团队"):
            notices.append(InfoBar.success(text, "操作完成", parent=tm, position=InfoBarPosition.BOTTOM))
        qtbot.wait(220)
        for control in (chat.input_area, chat.current_model_btn):
            point = control.mapTo(tm, control.rect().center())
            target = tm.childAt(point)
            assert target is control or control.isAncestorOf(target)
            qtbot.mouseClick(target, Qt.LeftButton, pos=target.mapFrom(tm, point))
        qtbot.waitUntil(chat._model_selector_visible)
    finally:
        if chat._model_selector_visible():
            chat._model_selector_card.dismiss()
        for bar in notices:
            bar.close()
        tm.resize(size)
        tm._splitter.setSizes(widths)


def test_import_protects_local_archives_and_existing_files(ui_app, qtbot, tmp_path, monkeypatch):
    from PyQt5.QtWidgets import QFileDialog

    from plugins.qt_frontend.qt.info_bar import InfoBar

    chat, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    extracted = tmp_path / "extracted"
    original = tmp_path / "original"
    for folder, text in ((original, "本地改动"), (extracted, "导入内容")):
        (folder / "src").mkdir(parents=True)
        (folder / "src" / "note").write_bytes(text.encode())
    files = [tmp_path / f"user-{i}.drifox_project" for i in range(2)]
    for path in files:
        path.write_bytes(b"keep")
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *args: ([str(p) for p in files], ""))
    from plugins.foundation.utils import app_paths

    monkeypatch.setattr(app_paths, "get_default_workspaces_dir", lambda override="": tmp_path / "workspace")
    monkeypatch.setattr(
        chat.history_manager,
        "import_project_archive",
        lambda path: dict(project_name="demo", session_count=2, extract_dir=str(extracted), original_root=str(original)),
    )
    chat._on_import_project_from_file()
    assert all(p.read_bytes() == b"keep" for p in files)
    assert (original / "src" / "note").read_text() == "本地改动"
    assert [p.read_text() for p in tmp_path.glob("workspace/*/src/note")] == ["导入内容"] * 2
    bars = [b for b in tm.findChildren(InfoBar) if b.isVisible() and "2 / 2" in b.titleLabel.text()]
    assert len(bars) == 1
    assert all(path.name in bars[0].contentLabel.text() for path in files)
    bars[0].close()


@pytest.mark.parametrize("action", ["activity", "cancel", "card", "title"])
def test_large_branch_preparation(ui_app, qtbot, monkeypatch, action):
    chat, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(chat)
    history = chat.history_manager
    source = _seed_history(chat, _make_messages(300, False), "branch-" + action)
    chat._switch_to_session_by_id(source)
    current = chat.session_manager.get_current_session()
    original = current.messages[0]["content"]
    entered, release, completed = Event(), Event(), Event()
    main = get_ident()
    prepare = history.prepare_branch_save
    workers = []

    def delayed(messages):
        workers.append(get_ident())
        entered.set()
        try:
            assert release.wait(5)
            return prepare(messages)
        finally:
            completed.set()

    monkeypatch.setattr(history, "prepare_branch_save", delayed)
    monkeypatch.setattr(tm._activity_strip, "session_at", lambda index: source)
    created = None
    try:
        if action == "card":
            chat._on_branch_from_card_requested(259)
        elif action == "title":
            chat._safe_duplicate_window(branch=True)
        else:
            tm._on_tab_branch_requested(0)
        qtbot.waitUntil(entered.is_set)
        assert len(workers) == 1 and main not in workers
        assert chat._current_session_id == source
        chat.input_area.setPlainText("等待期间仍能打字")
        if action == "cancel":
            assert _session_manage(chat)["request_select"](source)
            release.set()
            qtbot.waitUntil(completed.is_set)
            qtbot.wait(50)
            assert chat._current_session_id == source
            assert chat.input_area.toPlainText() == "等待期间仍能打字"
            return
        current.messages[0]["content"] = "此后源会话有修改"
        with qtbot.waitSignal(chat._branch_ready, timeout=8000):
            release.set()
        created = chat._current_session_id
        assert created != source
        branch = chat.session_manager.get_current_session()
        assert chat._prepared_history.matches(branch)
        assert len(branch.messages) == (520 if action == "card" else 600)
        assert branch.messages[0]["content"] == original
        assert chat._current_project == "UI测试项目"
        saved = history._session_store.get_full_session(created)
        assert len(saved["messages"]) == len(branch.messages)
        assert saved["messages"][0]["content"] == original
    finally:
        release.set()
        chat.input_area.clear()
        _reset_to_empty_session(chat)
        for sid in {source, created} - {None}:
            history.delete_history_by_id(sid, missing_ok=True)
