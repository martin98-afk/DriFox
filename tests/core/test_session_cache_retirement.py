"""退出管理器只清除相关派生数据，保留外部持有的会话及其消息。"""

import pytest

from plugins.session_backend.core.conversation import message_content as content
from plugins.session_backend.core.conversation.chat_session import ChatSession, SessionManager
from plugins.foundation.infra import token_estimator as tokens
from plugins.storage_backend.utils.history_manager import HistoryManager
from tests.utils.test_history_manager import _FakeSessionStore


@pytest.mark.parametrize("action", ["delete", "replace", "duplicate", "evict"])
def test_departing_session_drops_only_its_own_derived_lists(action):
    manager = SessionManager(max_cached=2)
    kept = manager.create_new_session()
    kept.add_user_message("正在运行")
    manager.set_pin_predicate(lambda sid: sid == kept.session_id)
    old = manager.create_new_session()
    old.add_user_message("大段正文" * 8192)
    messages = old.messages
    projected = content.consolidate_messages(messages, owner=old)
    old._send_prep_cache = {"messages": projected}
    kept_projected = content.consolidate_messages(kept.messages, owner=kept)
    for rows in (messages, projected, kept_projected):
        tokens.count_messages_tokens(rows)
    retired = {id(messages), id(projected)}
    assert retired.issubset({id(entry[0]) for entry in tokens._get_token_cache()})

    if action == "delete":
        assert manager.delete_session(1)
    elif action == "replace":
        manager.set_current_session(ChatSession())
    elif action == "duplicate":
        manager.sessions.append(ChatSession())
        manager.current_index = 2
        replacement = ChatSession()
        replacement.session_id = old.session_id
        manager.set_current_session(replacement)
        assert manager.get_current_session() is replacement
    else:
        manager.create_new_session()

    assert old not in manager.sessions and kept in manager.sessions
    assert old.messages is messages and len(old.messages[0]["content"]) == 32768
    assert old._send_prep_cache is None
    assert all(key[0] not in retired for key in content._get_consolidate_cache()["_entries"])
    assert all(id(entry[0]) not in retired for entry in tokens._get_token_cache())
    assert all(key[0] not in retired for key in tokens._get_prefix_cursors())
    assert content.consolidate_messages(kept.messages, owner=kept) is kept_projected
    assert any(entry[0] is kept_projected for entry in tokens._get_token_cache())
    kept._discard_message_caches()


def test_old_access_records_are_pruned_in_one_pass():
    class Sessions(list):
        walks = 0

        def __iter__(self):
            self.walks += 1
            return super().__iter__()

    manager = SessionManager(max_cached=2)
    sessions = Sessions(ChatSession() for _ in range(12))
    manager.sessions = sessions
    manager.current_index = 3
    live = {s.session_id for s in sessions}
    manager._last_access = dict.fromkeys(live | {"obsolete"}, 1.0)
    sessions.walks = 0
    assert manager.get_current_session() is sessions[3]
    assert set(manager._last_access) == live and sessions.walks == 1


def test_batch_release_keeps_order_current_pinned_and_pending(monkeypatch):
    manager = SessionManager(max_cached=3)
    sessions = [ChatSession() for _ in range(8)]
    manager.sessions = sessions.copy()
    original = manager.sessions
    manager.current_index = 4
    manager._last_access = {session.session_id: float(index) for index, session in enumerate(sessions)}
    manager.set_pin_predicate(lambda sid: sid == sessions[1].session_id)
    history = HistoryManager.__new__(HistoryManager)
    history._use_sqlite = True
    history._session_store = _FakeSessionStore([])
    monkeypatch.setattr(history, "_ensure_history_loaded", lambda: None)
    history._pending_save_session_id = sessions[3].session_id
    history._history_sessions = [
        {"session_id": session.session_id, "messages": [{"role": "user", "content": "消息"}], "preview": "消息"}
        for session in sessions
    ]
    releases = []

    def release(active):
        releases.append(active)
        history.release_messages_except(active)

    manager.set_history_release(release)
    manager._evict_if_needed()
    expected = [sessions[1], sessions[4], sessions[7]]
    assert original is manager.sessions and original == expected
    assert manager.get_current_session() is sessions[4]
    assert releases == [{s.session_id for s in expected}]
    assert set(manager._last_access) == releases[0]
    assert [i for i, record in enumerate(history._history_sessions) if record["messages"]] == [1, 3, 4, 7]
    manager._evict_if_needed()
    assert len(releases) == 1


def test_custom_eviction_callback_still_observes_each_removal():
    manager = SessionManager(max_cached=2)
    sessions = [ChatSession() for _ in range(5)]
    manager.sessions = sessions.copy()
    manager.current_index = 1
    manager._last_access = {s.session_id: float(5 - i) for i, s in enumerate(sessions)}
    observed = []
    manager.set_history_release(lambda active: pytest.fail("自定义逐条回调已替换默认释放器"))
    manager.set_on_evict(lambda sid: observed.append((sid, len(manager.sessions))))
    manager._evict_if_needed()
    assert observed == [(sessions[i].session_id, i) for i in (4, 3, 2)]
    assert manager.sessions == sessions[:2]
    assert manager.get_current_session() is sessions[1]
