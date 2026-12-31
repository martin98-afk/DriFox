"""完整工具批次只在需要恢复的会话启用，单轮 CLI 退出后恢复原有选项。"""

from io import StringIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.cli import cli_oneshot
from plugins.session_backend import dependencies
from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.session_backend.core.conversation.config import ConversationConfig
from plugins.session_backend.core.conversation.execution import SessionExecution


@pytest.mark.parametrize("outcome", ["success", "cancel", "refused", "raise", "wait_error", "no_journal", "enabled"])
def test_cli_scopes_checkpoint_to_journal_turn(outcome, monkeypatch, tmp_path):
    session = ChatSession()
    previous = session.checkpoint_tools = outcome == "enabled"
    journal = outcome != "no_journal"
    storage = SimpleNamespace(save=Mock(return_value=True))
    if journal:
        storage.append_stream_part = Mock(return_value=True)
    args = SimpleNamespace(
        oneshot="prompt",
        resume=None,
        fork=None,
        output_schema=None,
        output=StringIO(),
        jsonl=True,
        json=False,
        workdir=tmp_path,
    )
    callbacks = {}

    def send(prompt):
        assert session.checkpoint_tools is journal
        if outcome == "raise":
            raise RuntimeError("send")
        if outcome == "refused":
            return False
        callbacks["messages_updated"]([{"role": "user", "content": prompt}])
        assert storage.save.call_count == int(journal)
        return True

    def wait(done):
        assert session.checkpoint_tools is journal
        if outcome == "wait_error":
            raise RuntimeError("wait")
        if outcome == "cancel":
            callbacks["error"]("已取消")
        else:
            callbacks["stream_finished"]("done")
        assert done()

    monkeypatch.setattr(cli_oneshot, "dispatch", SimpleNamespace(wait_for=wait))
    backend = SimpleNamespace(
        get_session_storage=lambda: storage,
        get_current_session=lambda: session,
        set_all_callbacks=callbacks.update,
        send_message_to_engine=send,
    )
    if outcome in {"raise", "wait_error"}:
        with pytest.raises(RuntimeError, match="send|wait"):
            cli_oneshot.run_oneshot(backend, args)
    else:
        assert cli_oneshot.run_oneshot(backend, args) == int(outcome in {"cancel", "refused"})
    assert session.checkpoint_tools is previous
    for save in storage.save.call_args_list:
        record = save.args[0]
        assert "checkpoint_tools" not in record
        assert "checkpoint_tools" not in record["metadata"]


@pytest.mark.parametrize("kind", ["interactive", "background", "journal"])
def test_execution_passes_only_requested_checkpoints(kind, monkeypatch):
    session = ChatSession()
    if kind == "background":
        session.metadata["background_owner"] = "channel"
    if kind == "journal":
        session.checkpoint_tools = True
    core = Mock()
    core.session_manager.get_current_session.return_value = session
    connection = Mock()
    monkeypatch.setattr(dependencies, "connection", SimpleNamespace(RuntimeConnection=connection))
    run = SessionExecution(core, ConversationConfig(), None, None)
    assert run.execute([], {}, [], runtime=SimpleNamespace(id="test"))
    assert connection.call_args.kwargs["checkpoint_tools"] is (kind != "interactive")
