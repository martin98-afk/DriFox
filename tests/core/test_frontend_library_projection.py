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


def test_export_projection_resolves_full_and_pending_messages_at_storage(monkeypatch):
    from plugins.storage_backend import dependencies
    from copy import deepcopy

    full = [{"role": "user", "content": "question"}, {"role": "assistant", "content": "answer"}]
    reader = Mock(return_value=deepcopy(full))
    monkeypatch.setattr(dependencies, "active", lambda: SimpleNamespace(get_full_messages=reader))
    history = HistoryManager.__new__(HistoryManager)
    snapshot = {"session_id": "s", "title": "Export", "project": "p", "messages": full[:1]}
    before = deepcopy(snapshot)
    record = history.frontend_export_record(snapshot)
    assert record["session_id"] == "s" and record["project"] == "p"
    assert [m["content"] for m in record["messages"]] == ["question", "answer"]
    assert snapshot == before
    reader.assert_called_once_with("s")
    # The durable record is behind the live stream. The live tail remains exportable.
    snapshot["messages"] = [*full, {"role": "user", "content": "new question"}]
    assert history.frontend_export_record(snapshot)["messages"][-1]["content"] == "new question"
    reader.side_effect = OSError("temporary storage failure")
    assert history.frontend_export_record(snapshot)["messages"][-1]["content"] == "new question"
    assert history.frontend_export_record({"session_id": "", "messages": []}) == {}
