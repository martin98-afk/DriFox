"""后台合并的消息身份、插件元数据和分支中的工具调用配对。"""

from copy import deepcopy

import pytest

from plugins.session_backend.core.conversation import message_merge as merge
from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.session_backend.core.conversation.message_content import messages_to_responses_input, truncate_messages_at
from plugins.storage_backend.store.session_store import SessionStore
from plugins.storage_backend.utils.db_manager import DatabaseManager


def test_non_json_metadata_does_not_duplicate_a_stamped_legacy_input():
    user = {"role": "user", "content": "旧输入", "params": {"raw": b"data"}}
    reply = {"role": "assistant", "content": "回复", "raw": b"plugin"}
    stamped = [dict(user, _identity={"name": "乙"}), dict(reply, elapsed=4.5)]
    assert merge.merge_worker_messages([user, reply], stamped) == stamped
    assert "_identity" not in user and "elapsed" not in reply


def test_stable_turns_never_serialize_attachments(monkeypatch):
    photo = [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + "A" * 32768}}]
    question = {"role": "user", "content": photo, "_turn_id": "original"}
    answer = {"role": "assistant", "content": "已读"}
    extra = dict(question, _turn_id="late")
    fingerprint = merge.worker_message_fingerprint

    def track(message):
        assert "_turn_id" not in message
        return fingerprint(message)

    monkeypatch.setattr(merge, "worker_message_fingerprint", track)
    result = merge.merge_worker_messages([question, answer], [question.copy(), answer.copy(), extra, extra.copy()])
    assert result == [question, answer, extra]


@pytest.mark.parametrize("field", ["content", "reasoning_content"])
def test_long_reordered_replies_match_exact_text_without_encoding_it(monkeypatch, field):
    common = "独立内容" * 8192
    first = {"role": "assistant", field: common + "甲"}
    other = {"role": "assistant", field: common + "乙"}
    dumps = merge.orjson.dumps

    def encode(data, **options):
        assert not isinstance(data, dict) or len(data.get(field) or "") < 1024
        return dumps(data, **options)

    monkeypatch.setattr(merge.orjson, "dumps", encode)
    result = merge.merge_worker_messages(
        [first, other, first.copy()], [dict(other, elapsed=2), dict(first, elapsed=1), dict(first, elapsed=3)]
    )
    assert result == [dict(first, elapsed=1), dict(other, elapsed=2), dict(first, elapsed=3)]


def test_branch_never_reuses_previous_result_for_an_unfinished_call():
    call = {"role": "assistant", "tool_calls": [{"id": "a"}]}
    answer = {"role": "tool", "tool_call_id": "a", "content": "第一次"}
    again = {"role": "assistant", "content": "再查一次", "tool_calls": [{"id": "a"}, {"id": "b"}]}
    partial = {"role": "tool", "tool_call_id": "b", "content": "第二次"}
    history = [call, answer, again, partial, dict(answer, content="第三次")]
    result = truncate_messages_at(history, 3)
    assert result == [call, answer, dict(again, tool_calls=[{"id": "b"}]), partial]
    assert len(again["tool_calls"]) == 2
    assert result[0] is call and result[-1] is partial
    assert truncate_messages_at(history, 4) == history


def test_branch_drops_early_or_duplicate_results_and_unidentified_calls():
    call = {"role": "assistant", "tool_calls": [{"id": "x"}, {"id": "x"}, {}, None]}
    orphan = {"role": "tool", "tool_call_id": "x", "content": "早于声明"}
    hook = {"role": "user", "content": "提醒", "_hook_event": "PreToolUse"}
    answer = dict(orphan, content="完成")
    history = [orphan, call, hook, answer, answer.copy(), {"role": "tool"}]
    assert truncate_messages_at(history, 0) == []
    assert truncate_messages_at(history, 2) == [hook]
    assert truncate_messages_at(history, 100) == [dict(call, tool_calls=[{"id": "x"}]), hook, answer]


def test_responses_keeps_saved_image_only_turn_for_non_vision_model():
    saved_image = {"type": "image_ref", "image_ref": {"file": "saved.png", "session_id": "s1"}}
    user = {"role": "user", "content": [saved_image]}
    items, _ = messages_to_responses_input([user], supports_vision=False)
    assert items == [{"type": "message", "role": "user", "content": [{"type": "input_text", "text": "[图片]"}]}]
    assert user["content"] == [saved_image]


@pytest.mark.parametrize("malformed", [{"id": "a"}, 1])
def test_branch_strips_invalid_tool_call_containers(malformed):
    call = {"role": "assistant", "content": "正文", "tool_calls": malformed}
    assert truncate_messages_at([call], 0) == [{"role": "assistant", "content": "正文"}]
    assert call["tool_calls"] == malformed


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    store = SessionStore(str(tmp_path))
    try:
        yield store.session_repo
    finally:
        store.close()


@pytest.mark.parametrize("position", [0, 3, 20], ids=["head", "middle", "tail"])
@pytest.mark.parametrize("edit", ["append", "replace", "rewrite", "nested"])
def test_multimodal_edit_survives_sqlite_save_after_projection(repo, position, edit):
    blocks = [{"type": "text", "text": "old"}, {"type": "image_ref", "image_ref": {"file": "a.png", "session_id": "s"}}]
    rows = [{"role": "assistant", "content": str(i)} for i in range(20)]
    rows.insert(position, {"role": "user", "_turn_id": "turn", "content": blocks})
    session = ChatSession(messages=rows)
    first = session.to_dict()
    before = deepcopy(first["messages"][position]["content"])
    assert repo.save(first)
    content = session.messages[position]["content"]
    if edit == "append":
        content.append({"type": "text", "text": "new"})
    elif edit == "replace":
        content[0] = {"type": "text", "text": "new"}
    elif edit == "rewrite":
        content[0]["text"] = "new"
    else:
        content[1]["image_ref"]["file"] = "b.png"
    session.bump_messages_version()
    assert repo.save(session.to_dict())
    assert repo.get_full_messages(session.session_id)[position]["content"] == content
    assert first["messages"][position]["content"] == before
    assert session.get_context_messages()[position]["content"] == content


def test_legacy_string_subclass_from_sqlite_is_not_duplicated(repo):
    class Text(str):
        pass

    session = ChatSession(messages=[{"role": "user", "content": Text("same")}])
    assert repo.save(session.to_dict())
    restored = ChatSession.from_dict(repo.get_full_session(session.session_id))
    assert type(restored.messages[0]["content"]) is str
    assert merge.merge_worker_messages(session.messages, restored.messages) == restored.messages


@pytest.mark.parametrize("field", ["content", "reasoning_content"])
def test_reordered_string_subclass_uses_native_text_for_fingerprint(field):
    class Text(str):
        __hash__ = None

        def __str__(self):
            raise AssertionError("插件显示文案不能替代原始文本")

    left = {"role": "assistant", field: Text("first")}
    right = {"role": "assistant", field: Text("second")}
    restored = [{"role": "assistant", field: text, "elapsed": i} for i, text in enumerate(("second", "first"))]
    assert merge.merge_worker_messages([left, right], restored) == restored[::-1]


def test_warm_multimodal_projection_does_not_read_the_whole_history():
    seen = []

    class Record(dict):
        def get(self, name, default=None):
            if name == "content":
                seen.append(self["_turn_id"])
            return super().get(name, default)

    rows = [
        {"role": "user", "_turn_id": str(i), "content": [{"type": "image_ref", "image_ref": {"file": f"{i}.png"}}]}
        for i in range(100)
    ]
    session = ChatSession()
    session.messages = [Record(row) for row in rows]
    before = session.to_dict()["messages"]
    seen.clear()
    assert session.to_dict()["messages"] is before
    assert "50" not in seen
    session.messages[50]["content"][0]["image_ref"]["file"] = "new.png"
    session.bump_messages_version()
    assert session.to_dict()["messages"][50]["content"][0]["image_ref"]["file"] == "new.png"
    assert before[50]["content"][0]["image_ref"]["file"] == "50.png"
