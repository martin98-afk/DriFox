from types import SimpleNamespace
from unittest.mock import Mock

from plugins.storage_backend.utils.history_manager import HistoryManager


def test_history_page_and_session_project_projection():
    rows = [{"session_id": str(i), "title": f"Pump {i}", "project": "p", "messages": ["private"]} for i in range(500)]
    history = SimpleNamespace(get_history_list=Mock(return_value=rows))
    result = HistoryManager.frontend_history_page(history, "p", "PUMP", 10, 30)
    assert len(result["sessions"]) == 30 and result["more"]
    assert result["sessions"][0]["session_id"] == "10"
    assert all("messages" not in row for row in result["sessions"])
    assert HistoryManager.frontend_project_map(history, ["8", "17"]) == {"8": "p", "17": "p"}


def test_project_directory_reads_once(monkeypatch):
    from plugins.storage_backend import dependencies
    storage = SimpleNamespace(
        get_session_counts=Mock(return_value={"p": 9}),
        project_workdir=SimpleNamespace(list_all=Mock(return_value={"p": "/fixture/p"})),
    )
    monkeypatch.setattr(dependencies, "active", lambda: storage)
    history = SimpleNamespace(get_project_list=Mock(return_value=["p", "empty"]))
    assert HistoryManager.frontend_project_directory(history) == {
        "p": {"sessions": 9, "worktrees": 1, "root_dir": "/fixture/p"},
        "empty": {"sessions": 0, "worktrees": 0, "root_dir": ""},
    }
    storage.get_session_counts.assert_called_once_with()
    storage.project_workdir.list_all.assert_called_once_with()
