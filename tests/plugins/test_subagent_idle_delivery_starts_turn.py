def test_idle_internal_delivery_starts_parent_turn_without_duplicate_message():
    """回归：空闲父会话收到子代理结果后应启动新轮，历史里只保留一条结果。"""
    from app.core.conversation.chat_session import ChatSession

    session = ChatSession(session_id="parent")
    session.add_user_message("子代理结果", _hook_event="SubAgentFinished", _delivery_id="task-1", _hook_injected=True)
    assert sum(m.get("_delivery_id") == "task-1" for m in session.messages) == 1

