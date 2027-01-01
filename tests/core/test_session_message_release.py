# -*- coding: utf-8 -*-
"""会话消息体惰性释放 / 重载（内存治理）回归测试。

对应实现：``plugins/session_backend/core/chat_session.py``
- ``ChatSession.messages`` property（访问即重载）
- ``ChatSession.release_messages`` / ``ensure_messages``
- ``SessionManager._release_stale_messages``（只保留当前 + 最近 N 个常驻）

背景实测（dev 库 283MB / 1721 会话）：15 个会话全量常驻 = RSS +126.8MB，
单会话最大 +26.9MB；单会话重载 22-56ms。
"""

from unittest.mock import Mock

import pytest

from plugins.session_backend.core.conversation.chat_session import ChatSession, SessionManager
from plugins.session_backend.core.conversation.input_preparation import InputPreparation
from tests.core.test_history_storage_contract import BasicStore, open_history as open_history


def _msgs(tag: str, n: int = 5):
    return [{"role": "user", "content": f"{tag}-{i}"} for i in range(n)]


@pytest.fixture()
def manager():
    return SessionManager(keep_messages=2)


def test_no_release_without_loader(manager):
    """未注入 loader 时一律不释放：数据不可恢复就不释放。"""
    s1 = manager.create_new_session()
    s2 = manager.create_new_session()
    s3 = manager.create_new_session()
    s1.set_messages(_msgs("a"))
    s2.set_messages(_msgs("b"))
    s3.set_messages(_msgs("c"))
    assert not s1.messages_released
    assert not s2.messages_released
    assert not s3.messages_released
    assert len(s1.messages) == 5


def test_release_inactive_beyond_keep(manager):
    """超出 keep 且最久未访问的非活跃会话被释放，当前与最近的保留。"""
    reloaded = []

    def loader(sid):
        reloaded.append(sid)
        return _msgs("reloaded", 2)

    manager.set_messages_loader(loader)
    s1 = manager.create_new_session()
    s2 = manager.create_new_session()
    s3 = manager.create_new_session()
    s4 = manager.create_new_session()
    for s in (s1, s2, s3, s4):
        s.set_messages(_msgs(s.session_id[:4]))
    # 显式控制访问时间：s1 最久未访问
    manager._last_access[s1.session_id] = 1.0
    manager._last_access[s2.session_id] = 2.0
    manager._last_access[s3.session_id] = 3.0
    manager._release_stale_messages()

    assert s1.messages_released, "最久未访问的非活跃会话应被释放"
    assert not s2.messages_released
    assert not s3.messages_released
    assert not s4.messages_released, "当前会话永不释放"
    assert s1.message_count == 5, "释放后仍保留消息条数"


def test_access_triggers_reload(manager):
    """访问已释放会话的 messages 时自动重载，对调用方透明。"""
    manager.set_messages_loader(lambda sid: _msgs("reloaded", 3))
    s1 = manager.create_new_session()
    s2 = manager.create_new_session()
    s3 = manager.create_new_session()
    s4 = manager.create_new_session()
    for s in (s1, s2, s3, s4):
        s.set_messages(_msgs("x"))
    manager._last_access[s1.session_id] = 1.0
    manager._release_stale_messages()
    assert s1.messages_released

    assert len(s1.messages) == 3
    assert s1.messages[0]["content"] == "reloaded-0"
    assert not s1.messages_released


def test_switch_to_session_reloads(manager):
    """switch_to_session 到已释放会话时立即重载。"""
    manager.set_messages_loader(lambda sid: _msgs("reloaded", 4))
    s1 = manager.create_new_session()
    s2 = manager.create_new_session()
    s3 = manager.create_new_session()
    s4 = manager.create_new_session()
    for s in (s1, s2, s3, s4):
        s.set_messages(_msgs("x"))
    manager._last_access[s1.session_id] = 1.0
    manager._release_stale_messages()
    assert s1.messages_released

    manager.switch_to_session(0)
    assert manager.get_current_session() is s1
    assert not s1.messages_released
    assert len(s1.messages) == 4


@pytest.mark.parametrize("broken", [None, [{"role": "user", "content": "开头"}, None]])
def test_switch_waits_for_reload_before_detaching_the_active_session(manager, broken):
    loader = Mock(return_value=broken)
    manager.set_messages_loader(loader)
    target = manager.create_new_session()
    target.set_messages(_msgs("original"))
    active = manager.create_new_session()
    active.set_messages(_msgs("active", 1))
    assert target.release_messages() == 5
    accessed = manager._last_access.copy()

    manager.switch_to_session(0)
    assert manager.current_index == 1
    assert target.messages_released and target.message_count == 5
    assert manager._last_access == accessed
    assert active.messages == [{"role": "user", "content": "active-0", "params": {}}]
    loader.assert_called_once_with(target.session_id)

    loader.return_value = _msgs("recovered", 3)
    manager.switch_to_session(0)
    assert manager.get_current_session() is target
    assert [row["content"] for row in target.messages] == ["recovered-0", "recovered-1", "recovered-2"]


@pytest.mark.parametrize("index", [-1, 0, 2])
def test_failed_switch_does_not_publish_or_rebind_the_previous_session(manager, index):
    from plugins.session_backend.core.conversation.backend import ChatBackend

    manager.set_messages_loader(lambda sid: None)
    target = manager.create_new_session()
    target.set_messages(_msgs("old"))
    current = manager.create_new_session()
    assert target.release_messages()
    backend = Mock(_session_manager=manager, _owned_session_ids=set(), get_current_session=manager.get_current_session)

    ChatBackend.switch_session(backend, index)
    assert manager.get_current_session() is current
    backend._track_ui_session.assert_not_called()
    backend.session_changed.emit.assert_not_called()
    backend._publish_session_activity.assert_not_called()
    assert not backend._owned_session_ids


def test_switch_rechecks_target_when_session_order_changes(manager):
    target = manager.create_new_session()
    target.set_messages(_msgs("target"))
    other = manager.create_new_session()
    current = manager.create_new_session()

    def reorder(sid):
        manager.sessions[0], manager.sessions[1] = other, target
        return _msgs("loaded", 2)

    manager.set_messages_loader(reorder)
    assert target.release_messages()
    assert manager.switch_to_session(0, expected_session_id=target.session_id) is False
    assert manager.get_current_session() is current
    assert manager.switch_to_session(0, expected_session_id=target.session_id) is False
    assert manager.get_current_session() is current
    assert manager.switch_to_session(1, expected_session_id=target.session_id) is True
    assert manager.get_current_session() is target


def test_loader_unavailable_keeps_released(manager):
    """loader 返回 None（如 HistoryManager 未就绪）时保持已释放，不静默变空。"""
    manager.set_messages_loader(lambda sid: None)
    s1 = manager.create_new_session()
    s2 = manager.create_new_session()
    s3 = manager.create_new_session()
    s4 = manager.create_new_session()
    for s in (s1, s2, s3, s4):
        s.set_messages(_msgs("x"))
    manager._last_access[s1.session_id] = 1.0
    manager._release_stale_messages()
    assert s1.messages_released

    # 重载器不可用：不能把消息写成空列表（空消息被 save 覆盖 SQLite 就是丢历史）
    assert s1.messages == []
    assert s1.messages_released, "重载失败必须保持已释放状态，下次访问再试"


@pytest.mark.parametrize(
    "broken",
    [None, "错误", {"messages": []}, [*_msgs("部分", 1), None], [*_msgs("部分", 1), {}], [{"role": "unknown"}]],
)
def test_save_cannot_export_a_placeholder_or_partial_reload(broken):
    session = ChatSession(messages=_msgs("原消息", 2))
    session._messages_loader = Mock(side_effect=[broken, _msgs("原消息", 2)])
    assert session.release_messages() == 2

    with pytest.raises(RuntimeError, match="会话历史"):
        session.to_dict()
    assert session.messages_released and session._messages == [] and session.message_count == 2
    assert [row["content"] for row in session.to_dict()["messages"]] == ["原消息-0", "原消息-1"]
    assert not session.messages_released


def test_save_can_export_a_successfully_cleared_conversation():
    session = ChatSession(messages=_msgs("原消息", 2))
    session._messages_loader = Mock(return_value=[])
    assert session.release_messages() == 2
    assert session.to_dict()["messages"] == []
    assert not session.messages_released and session.message_count == 0


@pytest.mark.parametrize("role", ["user", "assistant"])
def test_failed_reload_does_not_append_to_a_placeholder_or_lose_the_append_on_retry(role):
    session = ChatSession(messages=_msgs("原消息", 2))
    session._messages_loader = Mock(side_effect=[None, _msgs("原消息", 2)])
    assert session.release_messages() == 2
    append = session.add_user_message if role == "user" else session.add_assistant_message

    with pytest.raises(RuntimeError, match="会话历史"):
        append("追加")
    assert session.messages_released and session.message_count == 2
    assert session._messages == []
    append("追加")
    assert [item["content"] for item in session.messages] == ["原消息-0", "原消息-1", "追加"]


@pytest.mark.parametrize("ephemeral", [False, True])
def test_preparation_does_not_run_hooks_or_deliver_without_the_original_conversation(ephemeral):
    session = ChatSession(messages=_msgs("原消息", 2))
    session._messages_loader = Mock(return_value=None)
    assert session.release_messages() == 2
    hooks, adapter, added = Mock(), Mock(), Mock()
    hooks.trigger_event.return_value = []
    adapter.build_messages.side_effect = lambda current, *_args, **_kw: list(current.messages)

    def prepare():
        worker = InputPreparation(
            hook_mgr=hooks,
            session=session,
            user_text="待发送",
            content_to_store="待发送",
            user_prompt_ctx=None,
            pre_user_ctx=None,
            post_user_ctx=None,
            llm_config={},
            adapter=adapter,
            current_agent=None,
            window_workdir=".",
            agent_manager=None,
            tool_resources=None,
            tools_provider=lambda sid: [],
            ephemeral=ephemeral,
        )
        worker.user_added.connect(added, mode="direct")
        worker.run()
        return worker

    blocked = prepare()
    assert blocked._error and "会话历史" in blocked._error
    assert session.messages_released and not session._messages
    hooks.trigger_event.assert_not_called()
    adapter.build_messages.assert_not_called()
    added.assert_not_called()
    session._messages_loader = lambda sid: _msgs("原消息", 2)
    retried = prepare()
    assert not retried._error
    assert [item["content"] for item in retried._messages] == ["原消息-0", "原消息-1", "待发送"]
    assert session.message_count == (2 if ephemeral else 3)
    assert added.call_count == (0 if ephemeral else 1)


def test_to_dict_reloads_before_export(manager):
    """to_dict（保存路径）在已释放时先重载，不会导出空消息覆盖库。"""
    manager.set_messages_loader(lambda sid: _msgs("reloaded", 6))
    s1 = manager.create_new_session()
    s2 = manager.create_new_session()
    s3 = manager.create_new_session()
    s4 = manager.create_new_session()
    for s in (s1, s2, s3, s4):
        s.set_messages(_msgs("x"))
    manager._last_access[s1.session_id] = 1.0
    manager._release_stale_messages()

    d = s1.to_dict()
    assert len(d["messages"]) == 6
    assert d["message_count"] == 6


def test_clear_resets_released_flag(manager):
    """clear() 后 released 标记复位，避免空列表被误判为已释放。"""
    s = ChatSession(name="t", messages=_msgs("y", 2))
    s._messages_loader = lambda sid: _msgs("z", 1)
    assert s.release_messages() == 2
    s.clear()
    assert not s.messages_released
    assert s.messages == []


# ══ 批 IV：evict hook（_on_evict）══
def test_hook_none_by_default(manager):
    """未注入 set_on_evict 时 _on_evict 为 None，淘汰路径静默跳过回调。"""
    assert manager._on_evict is None
    for _ in range(manager.max_cached_sessions + 3):
        s = manager.create_new_session()
        s.set_messages(_msgs("x", 2))
    # 不抛异常即通过（回调分支被 None 守卫跳过）


def test_on_evict_receives_evicted_sid(manager):
    """淘汰发生时回调收到被淘汰会话的 session_id。"""
    evicted = []
    manager.set_on_evict(evicted.append)
    first = manager.create_new_session()
    first.set_messages(_msgs("first", 2))
    manager._last_access[first.session_id] = 1.0
    for _ in range(manager.max_cached_sessions + 1):
        s = manager.create_new_session()
        s.set_messages(_msgs("x", 2))
    assert first.session_id in evicted, "最久未访问的会话应被淘汰并通知"


def test_on_evict_exception_isolated(manager):
    """回调抛异常不影响淘汰流程本身（异常被隔离记日志）。"""
    def boom(_sid):
        raise RuntimeError("hook boom")

    manager.set_on_evict(boom)
    first = manager.create_new_session()
    first.set_messages(_msgs("first", 2))
    manager._last_access[first.session_id] = 1.0
    for _ in range(manager.max_cached_sessions + 1):
        s = manager.create_new_session()
        s.set_messages(_msgs("x", 2))
    assert first.session_id not in [s.session_id for s in manager.sessions], "淘汰仍执行"
    assert manager.current_index >= 0, "索引一致性与主流程不受影响"


@pytest.mark.parametrize("durable", [True, False])
def test_evict_cleans_history_dict(manager, open_history, monkeypatch, durable):
    """驱逐后正文仍可读。持久化时回收缓存，仅内存模式保留唯一副本。"""
    monkeypatch.setenv("LLM_SESSION_SQLITE", "1" if durable else "0")
    hm = open_history(BasicStore())
    assert hm._use_sqlite is durable
    active = {s.session_id for s in manager.sessions}
    manager.set_on_evict(lambda sid: hm.release_messages_except(active))

    first = manager.create_new_session()
    first_sid = first.session_id
    first.set_messages(_msgs("first", 3))
    assert hm.save_session(first.messages, session_id=first_sid)
    assert hm.flush_for_exit()

    manager._last_access[first_sid] = 1.0
    for _ in range(manager.max_cached_sessions + 1):
        s = manager.create_new_session()
        s.set_messages(_msgs("x", 2))

    rec = next(r for r in hm._history_sessions if r["session_id"] == first_sid)
    assert first not in manager.sessions
    if durable:
        assert rec["messages"] == [], "有存储副本的正文应释放"
        assert rec["_messages_released"] is True
    else:
        assert rec["messages"] and not rec.get("_messages_released")
    assert [row["content"] for row in hm.get_session_messages(first_sid) or []] == ["first-0", "first-1", "first-2"]
