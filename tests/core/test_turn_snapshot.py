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
