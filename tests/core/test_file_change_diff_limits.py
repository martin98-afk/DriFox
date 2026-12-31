"""卡片差异回退和大文件审查的等价性。"""

import difflib
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.tool_backend.execution import file_changes

card = import_module("plugins.system-file-changes.ui.card_diff")
snapshots = import_module("plugins.system-file-changes.ui.snapshots")
PATCH = "--- old.py\n+++ new.py\n@@ -1 +1 @@\n-out\n+in"


def _session(content="", *, success=True):
    return SimpleNamespace(
        session_id="s",
        messages=[
            dict(role="user", content="修改文件"),
            dict(role="tool", name="edit", tool_call_id="call_10", content=content, diff=PATCH, success=success),
        ],
    )


def test_card_can_open_embedded_diff_without_recorder(monkeypatch):
    session = _session()
    host = SimpleNamespace(session_manager=SimpleNamespace(get_current_session=lambda: session))
    monkeypatch.setattr(file_changes, "executor_for", lambda scope: None)
    viewer = Mock()
    monkeypatch.setattr(card, "show_diff_viewer", viewer)
    card._on_card_diff_requested(host, 0)
    viewer.assert_called_once()
    assert 'data-type="added"' in viewer.call_args.args[1]


def test_fallback_matches_full_legacy_id_and_skips_failed_writes(monkeypatch):
    viewer = Mock()
    monkeypatch.setattr(card, "show_diff_viewer", viewer)
    session = _session("<tool>\ntool_call_id: call_10\n</tool>")
    assert not card._show_diff_from_messages_in_round(None, session, 0, ["call_1"])
    failed = _session("edit failed", success=False)
    assert not card._show_diff_from_messages_in_round(None, failed, 0, ["call_10"])
    legacy = _session("<tool>\r\ntool_call_id: call_1\r\n</tool>")
    assert card._show_diff_from_messages_in_round(None, legacy, 0, ["call_1"])
    viewer.assert_called_once()


def test_inline_headers_preserve_deletions_and_ignore_invalid_input():
    patch = "--- old.py\t2026\r\n+++ /dev/null\t2026\r\n@@ -1 +0,0 @@\r\n-removed\r\n"
    rows = []
    snapshots.append_message_diffs(rows, [], {"x": patch, "y": PATCH.replace("---", "bad")})
    assert rows == [dict(path="old.py", additions=0, deletions=1, operations=[], inline_diff=patch)]


def _normalized_lines(text):
    lines = text.splitlines(True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    return lines


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("", "one"),
        ("one\n", ""),
        ("", "a\n\n中文\x0b\f\x1c\x1d\x1e\x85\u2028\u2029"),
        ("\n\n\n", ""),
        ("", "👩‍💻\n" * 50_000),
        ("a" * 90_000, ""),
        ("old\n" * 20_000, "new\n" * 20_000),
        ("one\ntwo\nthree\n", "one\nthree\n"),
    ],
)
def test_snapshot_counts_and_review_match_unified_diff(monkeypatch, old, new):
    monkeypatch.setattr(file_changes, "_read_snapshots", lambda ops: (old, new))
    rows = file_changes.compute_file_changes([dict(file_path="文.py", backup_path="v.dfx")])
    before, after = old.splitlines(True), new.splitlines(True)
    opcodes = difflib.SequenceMatcher(None, before, after).get_opcodes()
    assert rows[0]["additions"] == sum(j - i for tag, _, _, i, j in opcodes if tag != "equal")
    assert rows[0]["deletions"] == sum(j - i for tag, i, j, _, _ in opcodes if tag != "equal")
    expected = "".join(
        difflib.unified_diff(_normalized_lines(old), _normalized_lines(new), fromfile="a/文.py", tofile="b/文.py")
    )
    _assert_review(rows, expected)


def test_new_and_deleted_files_read_saved_versions(tmp_path):
    created = tmp_path / "new.created.bak"
    deleted = tmp_path / "old.bak"
    created.write_bytes(b"")
    created.with_suffix(".after.bak").write_bytes(b"new\r\nline")
    deleted.write_bytes(b"old\rline\r\n")
    deleted.with_suffix(".deleted").write_bytes(b"")
    operations = [
        dict(file_path="new", backup_path=str(created)),
        dict(file_path="old", backup_path=str(deleted)),
    ]
    rows = file_changes.compute_file_changes(operations)
    assert [(r["additions"], r["deletions"]) for r in rows] == [(2, 0), (0, 2)]
    added = "--- a/new\n+++ b/new\n@@ -0,0 +1,2 @@\n+new\n+line\n"
    removed = "--- a/old\n+++ b/old\n@@ -1,2 +0,0 @@\n-old\n-line\n"
    _assert_review(rows, added + "\n\n" + removed)


def _assert_review(rows, expected):
    result = file_changes.compute_review_task(rows)
    description = result["task_description"]
    visible = description.split("```diff\n", 1)[1].split("\n```", 1)[0]
    assert result["truncated"] == (len(expected) > 60_000)
    if result["truncated"]:
        assert f"原始 {len(expected):,} 字符" in description
        assert visible == expected[:60_000] + "\n\n... (diff 已截断，仅展示前 60KB)"
    else:
        assert visible == expected


@pytest.mark.parametrize("leading", [59_990, 59_998, 59_999, 60_000, 60_001])
def test_review_limit_counts_separators_and_all_files(monkeypatch, leading):
    head = "中" * leading
    tail = "--- a/x\n+++ b/x\n@@ -0,0 +1 @@\n+new\n"
    rows = [
        dict(path="lead", operations=[], inline_diff=head),
        dict(path="x", operations=["x"]),
        dict(path="last", operations=[], inline_diff=PATCH),
    ]
    monkeypatch.setattr(file_changes, "_read_snapshots", lambda ops: ("", "new"))
    _assert_review(rows, "\n\n".join([head, tail, PATCH]))
    assert file_changes.compute_review_task(rows)["file_count"] == 3
