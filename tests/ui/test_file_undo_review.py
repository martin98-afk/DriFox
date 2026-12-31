"""从聊天撤销入口验证工作台的文件选择和恢复。"""

import pytest
from PyQt5.QtCore import Qt

from plugins.foundation.utils.file_operation_recorder import FileOperationRecorder


@pytest.mark.ui
@pytest.mark.parametrize(
    "action", ["restore", "keep", "close", "stale", "session_change", "missing_target", "missing_backup"]
)
def test_message_file_undo(ui_app, ui_session, qtbot, tmp_path, monkeypatch, action):
    owner = ui_session
    panel = ui_app["tm"].workbench_panel
    session = owner.session_manager.get_current_session()
    card = next(card for batch in reversed(owner._batch_cards) for card in batch or [] if card.role == "user")
    message_count = len(session.messages)
    operations = []
    for call, name, before in [("one", "a", b"original\r\n"), ("two", "b", b"keep"), ("three", "a", b"middle")]:
        path = tmp_path / name
        backup = tmp_path / (call + ".bak")
        backup.write_bytes(before)
        path.write_bytes(b"working tree")
        operations.append({"call_id": call, "file_path": str(path), "backup_path": str(backup)})

    if action == "missing_target":
        (tmp_path / "a").unlink()
    elif action == "missing_backup":
        (tmp_path / "two.bak").unlink()

    recorder = FileOperationRecorder()
    from plugins.session_backend.services.clients import by_scope

    monkeypatch.setattr(by_scope(owner._window_id).backend.tool_resources, "_file_recorder", recorder)
    monkeypatch.setattr(recorder, "get_operations_for_preview", lambda sid, call: [operations[int(call)]])
    monkeypatch.setattr(owner, "_get_all_tool_call_ids_from_round", lambda index: ["0", "1", "2"])
    owner._undo_from_message(card)
    review = owner._pending_file_undo
    qtbot.waitUntil(lambda: review.isVisible() and panel.current_tab_id() == review.tab_id)
    assert review.files.count() == 2
    if action == "missing_backup":
        assert not (review.files.item(1).flags() & Qt.ItemIsUserCheckable)
    review.select_all.click()
    assert not review.restore.isEnabled()
    review.files.item(0).setCheckState(Qt.Checked)
    assert review.restore.isEnabled()
    if action == "missing_target":
        assert not (tmp_path / "a").exists()
    else:
        assert (tmp_path / "a").read_bytes() == b"working tree"
    assert len(session.messages) == message_count
    if action == "close":
        panel._on_card_tab_close(review.tab_id)
    elif action == "session_change":
        owner._current_session_id = "another-session"
        try:
            review.restore.click()
        finally:
            owner._current_session_id = session.session_id
    elif action == "stale":
        (tmp_path / "a").write_bytes(b"external edit")
        review.restore.click()
        assert review.notice.isVisible() and not review.closed
        review.cancel.click()
    elif action == "keep":
        review.keep.click()
    else:
        review.restore.click()

    assert not panel.has_card_tab(review.tab_id)
    assert (tmp_path / "b").read_bytes() == b"working tree"
    if action in {"close", "stale", "session_change"}:
        assert (tmp_path / "a").read_bytes() == (b"external edit" if action == "stale" else b"working tree")
        assert len(session.messages) == message_count
        return
    assert len(session.messages) < message_count
    entry = owner._undo_store().peek()
    if action != "keep":
        assert (tmp_path / "a").read_bytes() == b"original\r\n"
        assert [op["file_path"] for op in entry.file_restore_ops] == [str(tmp_path / "a")]
        assert owner._restore_undo_entry(session, entry)
        if action == "missing_target":
            assert not (tmp_path / "a").exists()
        else:
            assert (tmp_path / "a").read_bytes() == b"working tree"
        assert (tmp_path / "one.bak").exists()
    else:
        assert entry.file_restore_ops == []
        assert (tmp_path / "a").read_bytes() == b"working tree"


@pytest.mark.ui
@pytest.mark.parametrize("action", ["restore", "later_edit", "missing_after", "created", "originally_empty"])
def test_assistant_changes_undo_preserves_messages(ui_app, ui_session, qtbot, tmp_path, monkeypatch, action):
    from importlib import import_module

    module = import_module("plugins.system-file-changes.ui.changes_panel")
    owner = ui_session
    session = owner.session_manager.get_current_session()
    count = len(session.messages)
    path = tmp_path / "sample.py"
    suffix = {"created": ".created.bak", "originally_empty": ".empty.bak"}.get(action, ".bak")
    backup = tmp_path / ("first" + suffix)
    before = b"" if action in {"created", "originally_empty"} else b"previous\r\n"
    backup.write_bytes(before)
    path.write_bytes(b"edited")
    if action != "missing_after":
        backup.with_suffix(".after.bak").write_bytes(b"edited")
    if action == "later_edit":
        path.write_bytes(b"manual")
    recorder = FileOperationRecorder()
    from plugins.session_backend.services.clients import by_scope

    monkeypatch.setattr(by_scope(owner._window_id).backend.tool_resources, "_file_recorder", recorder)
    op = {"file_path": str(path), "backup_path": str(backup)}
    panel = module.FileChangesPanel(owner)
    panel.set_changes(
        [{"path": str(path), "additions": 1, "deletions": 1, "operations": [op]}], owner, session.session_id
    )
    panel.undo.click()
    review = owner._pending_file_undo
    qtbot.waitUntil(review.isVisible)
    assert review.keep.isHidden()
    if action == "missing_after":
        assert not review.restore.isEnabled()
        review.cancel.click()
    else:
        review.restore.click()
    if action == "later_edit":
        assert not review.closed and path.read_bytes() == b"manual"
        review.cancel.click()
    elif action == "created":
        assert not path.exists()
    elif action == "missing_after":
        assert path.read_bytes() == b"edited"
    else:
        assert path.read_bytes() == before
    assert len(session.messages) == count
    panel.deleteLater()


@pytest.mark.ui
def test_versioned_undo_conflict_retry_and_merge(ui_app, ui_session, qtbot, tmp_path, monkeypatch):
    from importlib import import_module
    from pathlib import Path
    from types import SimpleNamespace

    from plugins.session_backend.services.clients import by_scope
    from plugins.tool_backend.execution.file_changes import _read_snapshots
    from plugins.qt_frontend.widgets.ui_helpers import generate_multi_file_diff_html

    owner = ui_session
    session = owner.session_manager.get_current_session()
    card = next(card for batch in reversed(owner._batch_cards) for card in batch or [] if card.role == "user")
    count = len(session.messages)
    target = tmp_path / "main.txt"
    rows = []
    store = SimpleNamespace(
        record_file_operation=lambda **op: rows.append(op) or True,
        get_file_operations_for_calls=lambda sid, calls: rows,
    )
    rec = FileOperationRecorder(store)
    rec._backup_base_dir = tmp_path / "backups" / "edits"
    monkeypatch.setattr(by_scope(owner._window_id).backend.tool_resources, "_file_recorder", rec)
    monkeypatch.setattr(owner, "_get_all_tool_call_ids_from_round", lambda index: ["edit1"])
    target.write_bytes(b"old\nnote\n")
    with rec.edit_transaction(session.session_id, "edit1", "edit", target, target.read_bytes(), b"new\nnote\n"):
        target.write_bytes(b"new\nnote\n")
    target.write_bytes(b"new\nmanual\n")
    report = generate_multi_file_diff_html(rows)
    assert str(target) in report.snapshots
    changes = import_module("plugins.system-file-changes.ui.snapshots")
    assert _read_snapshots(rows) == ("old\nnote\n", "new\nnote\n")
    # 卡片经公开服务审查快照，不得把此后手动编辑的内容算入本回合。
    task = changes.compute_review_task(changes.compute_file_changes(rows))
    assert "-old\n+new\n note\n" in task["task_description"]
    owner._undo_from_message(card)
    review = owner._pending_file_undo
    qtbot.waitUntil(review.isVisible)
    review.restore.click()
    qtbot.waitUntil(lambda: review.closed)
    assert target.read_bytes() == b"old\nmanual\n"
    assert len(session.messages) < count
    entry = owner._undo_store().peek()
    pin = Path(entry.file_restore_ops[0]["backup_path"])
    assert pin.is_file()
    target.write_bytes(b"custom\nmanual\n")
    owner._restore_deleted_message()
    assert owner._undo_store().peek() is entry and pin.exists()
    assert target.read_bytes() == b"custom\nmanual\n"
    assert len(session.messages) < count
    target.write_bytes(b"old\nlater\n")
    owner._restore_deleted_message()
    assert not pin.exists()
    assert target.read_bytes() == b"new\nlater\n"
    assert len(session.messages) == count
