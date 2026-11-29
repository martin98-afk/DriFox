import subprocess

import pytest

from app.core.tools.turn_snapshot import TurnSnapshots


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


def test_desktop_dialog_previews_and_restores_selected_file(qtbot, tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path
    from PyQt5.QtWidgets import QMessageBox

    module_path = Path(__file__).resolve().parents[2] / "plugins/worktree-manager/ui/turn_dialog.py"
    spec = importlib.util.spec_from_file_location("turn_dialog_test", module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    store = TurnSnapshots(tmp_path)
    store.marker.touch()
    (tmp_path / "draft.txt").write_bytes(b"previous\n")
    before = store.tree()
    (tmp_path / "draft.txt").write_bytes(b"changed\n")
    store.finish(before, "test")
    dialog = module.TurnDialog(str(tmp_path))
    qtbot.addWidget(dialog)
    dialog.show()
    qtbot.waitUntil(lambda: "+changed" in dialog.diff.toPlainText(), timeout=10000)
    assert dialog.files.selectedItems()[0].text() == "draft.txt" and dialog.record.isChecked()
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    dialog.restore.click()
    qtbot.waitUntil(lambda: dialog.status.text() == "已恢复所选文件。", timeout=10000)
    assert (tmp_path / "draft.txt").read_bytes() == b"previous\n"
