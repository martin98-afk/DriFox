import subprocess

import pytest

from plugins.tool_backend.execution.turn_snapshot import TurnSnapshots


def test_turn_preserves_staging_and_rejects_later_edits(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path)

    git("init", "-q")
    git("config", "core.autocrlf", "false")
    note = tmp_path / "note.txt"
    note.write_bytes(b"staged\n")
    git("add", "note.txt")
    note.write_bytes(b"user draft\n")
    assert TurnSnapshots.start(tmp_path) is None
    TurnSnapshots(tmp_path).marker.touch()
    store, before = TurnSnapshots.start(tmp_path)
    note.write_bytes(b"turn edit\n")
    extra = tmp_path / "added.bin"
    extra.write_bytes(b"\x00\xff")
    turn = store.finish(before, "example")
    assert store.list() == [turn]
    assert b"-user draft" in store.changes(turn, ["note.txt"])
    note.write_bytes(b"later\n")
    with pytest.raises(ValueError):
        store.changes(turn, ["added.bin", "note.txt"], restore=True)
    assert extra.exists() and note.read_bytes() == b"later\n"
    store.changes(turn, ["added.bin"], restore=True)
    assert not extra.exists()
    note.write_bytes(b"turn edit\n")
    store.changes(turn, ["note.txt"], restore=True)
    assert note.read_bytes() == b"user draft\n"
    assert git("show", ":note.txt") == b"staged\n"


def test_desktop_page_previews_and_restores_selected_file(qtbot, tmp_path):
    from importlib import import_module
    from PyQt5.QtWidgets import QApplication

    module = import_module("plugins.worktree-manager.ui.worktree_page")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    store = TurnSnapshots(tmp_path)
    store.marker.touch()
    (tmp_path / "draft.txt").write_bytes(b"previous\n")
    before = store.tree()
    (tmp_path / "draft.txt").write_bytes(b"changed\n")
    store.finish(before, "test")
    host = module.SystemWorktreePage()
    qtbot.addWidget(host)
    host._mount_workdir_card(str(tmp_path), is_git=True)
    host.show()
    host._workdir_card._turns.click()
    page = host._turn_page
    assert host._pages.currentWidget() is page
    assert not page.isWindow() and QApplication.activeModalWidget() is None
    qtbot.waitUntil(lambda: "+changed" in page.diff.toPlainText(), timeout=10000)
    assert page.files.selectedItems()[0].text() == "draft.txt" and page.record.isChecked()
    from unittest.mock import Mock

    chat = Mock()
    host.set_context_provider(lambda: {"main_widget": chat})
    page.review.click()
    patch, root = chat.open_worktree_diff.call_args.args
    assert root == tmp_path and "-previous" in patch and "+changed" in patch
    page.restore.click()
    page.cancel_restore.click()
    assert (tmp_path / "draft.txt").read_bytes() == b"changed\n"
    page.restore.click()
    page.confirm_restore.click()
    qtbot.waitUntil(lambda: page.status.text() == "已恢复所选文件。", timeout=10000)
    assert (tmp_path / "draft.txt").read_bytes() == b"previous\n"
    host._back.click()
    assert host._turn_page is None and host._pages.currentIndex() == 0
    host._workdir_card._turns.click()
    host.set_project("other", "")
    assert host._turn_page is None and host._pages.currentIndex() == 0
