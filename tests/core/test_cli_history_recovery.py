"""历史无法完整读取时，CLI 不得继续推理、覆盖原会话或创建残缺分支。"""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from benchmarks.harness.local_model import Scenario, endpoint
from benchmarks.harness.reliability import ROOT, environment
from plugins.cli import cli_oneshot
from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.storage_backend.store.session_store import SessionStore
from plugins.storage_backend.utils.db_manager import DatabaseManager


@pytest.mark.parametrize("mode", ["--resume", "--fork"])
@pytest.mark.parametrize("corrupt", [True, False], ids=["unreadable-extra", "empty-session"])
def test_cli_sqlite_distinguishes_unreadable_history_from_empty(mode, corrupt, monkeypatch, tmp_path):
    data = tmp_path / "data"
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    with closing(SessionStore(str(data))) as store:
        repo = store.session_repo
        assert repo is not None
        history = []
        if corrupt:
            for i in range(4):
                history.append({"role": "user", "content": f"question {i}"})
                history.append({"role": "assistant", "content": f"answer {i}"})
            history[1]["reasoning_content"] = "older reason"
        source = ChatSession(messages=history)
        sid = source.session_id
        assert repo.save(source.to_dict())
        if corrupt:
            with repo._db.atomic_write() as conn:
                update = conn.execute(
                    "UPDATE session_message_objects SET extra=? WHERE session_id=? AND extra IS NOT NULL", (b"bad", sid)
                )
                assert update.rowcount > 0
            preview = repo.get(sid)
            assert preview and len(preview["messages"]) == 8
            assert repo.get_full_session(sid) is None
            assert repo.get_full_messages(sid) == []
        else:
            empty = repo.get_full_session(sid)
            assert empty is not None and empty["messages"] == []

    def versions():
        with closing(sqlite3.connect((data / "sessions.db").as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute("SELECT session_id, messages, message_count FROM sessions ORDER BY session_id").fetchall()

    before = versions()
    with endpoint() as server:
        server.scenario = Scenario("default", 0)
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "cli.py"),
                "chat",
                "-w",
                str(work),
                "-z",
                "-",
                "--jsonl",
                "--model",
                "local-test",
                "--api-base",
                server.url,
                "--api-key",
                "local-test",
                mode,
                sid,
            ],
            input="new question",
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=work,
            env=environment(data),
            timeout=40,
        )
        events = [json.loads(line) for line in proc.stdout.splitlines()]
        after = versions()
        if corrupt:
            assert (proc.returncode, server.scenario.requests) == (1, 0), (events, after)
            assert len(events) == 1 and events[0]["type"] == "turn.failed"
            assert "完整读取" in events[0]["error"] and sid in events[0]["error"]
            assert after == before
        else:
            assert (proc.returncode, server.scenario.requests) == (0, 1), (events, proc.stderr[-500:])
            assert events[-1]["type"] == "turn.completed" and events[-1]["content"] == "done-781"
            assert (events[-1]["session_id"] == sid) is (mode == "--resume")
            assert len(after) == (2 if mode == "--fork" else 1)
            with closing(SessionStore(str(data))) as reopened:
                saved = reopened.get_full_messages(events[-1]["session_id"])
                assert [(m["role"], m["content"]) for m in saved[-2:]] == [
                    ("user", "new question"),
                    ("assistant", "done-781"),
                ]
            if mode == "--fork":
                assert before[0] in after


@pytest.mark.parametrize(
    ("reader", "result"),
    [
        ("get_full_messages", None),
        ("get_full_messages", []),
        ("get_full_messages", [{"role": "user", "content": "first"}]),
        ("get_full_session", None),
        ("get_full_session", {"session_id": "original", "messages": [], "message_count": 8}),
    ],
)
def test_incomplete_history_never_installs_or_saves_session(reader, result):
    preview = [{"role": "user", "content": "first"}, {"role": "assistant", "content": "second"}]
    read = Mock(return_value=result)
    storage = SimpleNamespace(
        get=Mock(return_value={"session_id": "original", "messages": preview}),
        save=Mock(),
        **{reader: read},
    )
    backend = Mock()
    backend.get_session_storage.return_value = storage
    backend.send_message_to_engine.side_effect = AssertionError("inference attempted")
    args = SimpleNamespace(oneshot="next", output_schema=None, resume="original", fork=None, json=False, jsonl=False)
    with pytest.raises(ValueError, match="完整读取"):
        cli_oneshot.run_oneshot(backend, args)
    read.assert_called_once_with("original")
    if reader == "get_full_session":
        storage.get.assert_not_called()
    backend.set_current_session.assert_not_called()
    backend.send_message_to_engine.assert_not_called()
    storage.save.assert_not_called()
