"""验证确认后重新检查，不驱动真实桌面或用户文件。"""

from unittest.mock import Mock

import pytest


def test_cancel_or_snapshot_replacement_prevents_staging(tmp_path):
    from plugins.qt_frontend.dependencies import edit_review

    target = tmp_path / "document.txt"
    before = tmp_path / "document.bak"
    after = tmp_path / "document.after.bak"
    target.write_bytes(b"new")
    before.write_bytes(b"old")
    after.write_bytes(b"new")
    ops = [{"file_path": str(target), "backup_path": str(before)}]
    [(_, _, _, _, pair)] = edit_review.diff_sources(ops, False, False)
    stage = Mock()
    assert edit_review.toggle_change(target, tmp_path, pair, set(), 0, True, lambda *_: False, stage) == "已取消"

    def confirm(*args):
        after.write_bytes(b"replaced")
        return True

    with pytest.raises(ValueError, match="快照已变化"):
        edit_review.toggle_change(target, tmp_path, pair, set(), 0, True, confirm, stage)
    stage.assert_not_called()
    assert target.read_bytes() == b"new"


def test_cleanup_bound_to_application_data(monkeypatch, tmp_path):
    from plugins.foundation.utils import edit_review

    cleanup = Mock(return_value={"file_backups_removed": ["sensitive"], "snapshots_removed": []})
    monkeypatch.setattr(edit_review, "get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(edit_review.versions, "cleanup_backups_partitioned", cleanup)
    assert edit_review.cleanup(0) == {"edits": 0, "snapshots": 0}
    cleanup.assert_not_called()
    assert edit_review.cleanup(100) == {"edits": 1, "snapshots": 0}
    cleanup.assert_called_once_with(tmp_path / "backups", 100)
