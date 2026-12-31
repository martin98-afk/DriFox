# -*- coding: utf-8 -*-
"""S2 验收：每会话 token 投影 = 实际发送（工具结果截断后）

验收标准：
1. snapshot 的 used_tokens 基于截断后的工具结果（与实际 build_messages 发送一致）
2. pruned_tokens 返回节省量（raw - pruned），供 UI 展示
3. 原始 session.messages 不被修改（可追溯）
4. 短结果 / 无会话场景不破坏
"""
import pytest

from plugins.context_pipeline.core.context.builder import TOOL_RESULT_MAX_LEN, prune_tool_result
from plugins.session_backend.core.engines.ui.engine import UIEngine
from plugins.foundation.infra.token_estimator import per_message_tokens


class _FakeCore:
    class _ContextBuilder:
        def get_context_budget(self, llm_config):
            return 200000

    def __init__(self):
        self.context_builder = self._ContextBuilder()
        self.permission_cache = None


class _FakeSession:
    def __init__(self, messages, system_prompt=""):
        self.messages = messages
        self.system_prompt = system_prompt
        self.session_id = "s2-test"


def _engine(session, model="gpt-4o"):
    engine = UIEngine.__new__(UIEngine)
    engine._conversation_core = _FakeCore()
    engine._session_manager = type("SM", (), {"get_current_session": lambda s: session})()
    engine._get_model_config = lambda: {"model": model, "max_tokens": 8000}
    engine._current_agent = "build"
    engine._get_agent_manager = lambda: _FakeAgentMgr()
    engine._tool_resources = type("TE", (), {"_builtin_tools": None})()
    engine._backend = None
    engine._callbacks = {}
    engine._api_mode = False
    engine._worker_callbacks = {}
    engine._tools_snapshot = {
        "key": (getattr(session, "session_id", ""), "build", False),
        "tools": [],
        "hash": "empty",
    }
    engine._tools_schema_cache = {"timestamp": 0.0, "tools": [], "tokens": 0}
    return engine


class _FakeAgentMgr:
    def get_agent_tools_schema(self, *a, **k):
        return []


def _session_with_long_tool(long_chars=30000):
    return _FakeSession([
        {"role": "user", "content": "执行命令"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "name": "bash", "content": "T" * long_chars, "success": True},
        {"role": "assistant", "content": "完成"},
    ])


class TestSnapshotPruneProjection:
    def test_snapshot_uses_pruned_tokens(self):
        """已定稿的历史内容，即使大于当前阈值，UI 也应按保存值估算。"""
        session = _session_with_long_tool()
        session.messages[2]["_context_ingested"] = True
        engine = _engine(session)
        snap = engine.get_context_usage_snapshot(session=session, llm_config={"model": "gpt-4o", "max_tokens": 8000})
        # 此结果已定稿，例如来自先前更宽的配置。
        assert snap["pruned_tokens"] == 0, "未超预算时不应截断"
        tool_entry = [b for b in snap["breakdown"] if b["key"] == "tool"]
        assert tool_entry, "应有工具结果占比"
        raw_tool = sum(
            per_message_tokens(m, "gpt-4o")
            for m in session.messages
            if m.get("role") == "tool"
        )
        assert tool_entry[0]["tokens"] == raw_tool, "未超预算时投影应等于原始发送值"

    def test_pruned_tokens_reported_as_zero(self):
        """send 阶段不再裁剪：超预算也不报节省量，投影等于原始。

        P0-1 起 tool_prune 只在 ingest 生效（send 阶段按运行时模型窗口重裁历史会
        击穿前缀缓存）。未定稿的存量超长结果靠一次性回填落盘处理，不在投影链路截断。
        """
        session = _session_with_long_tool(50000)
        engine = _engine(session)
        snap = engine.get_context_usage_snapshot(
            session=session,
            llm_config={"model": "gpt-4o", "context_limit": 12000, "max_tokens": 8000},
        )
        assert snap["pruned_tokens"] == 0, "send 阶段不再裁剪，不应报告节省量"
        # 与 unit 量化口径一致：投影应等于原始 tool token
        raw_tool = sum(per_message_tokens(m, "gpt-4o") for m in session.messages if m.get("role") == "tool")
        tool_entry = [b for b in snap["breakdown"] if b["key"] == "tool"]
        assert tool_entry and tool_entry[0]["tokens"] == raw_tool

    def test_snapshot_uses_raw_tokens_when_over_budget(self):
        """超预算：投影仍等于原始（send/ui 不再裁剪，见 P0-1）"""
        session = _session_with_long_tool()
        engine = _engine(session)
        snap = engine.get_context_usage_snapshot(
            session=session,
            llm_config={"model": "gpt-4o", "context_limit": 12000, "max_tokens": 8000},
        )
        assert snap["pruned_tokens"] == 0, "send/ui 不再裁剪，pruned_tokens 应为 0"
        tool_entry = [b for b in snap["breakdown"] if b["key"] == "tool"]
        assert tool_entry, "应有工具结果占比"
        raw_tool = sum(
            per_message_tokens(m, "gpt-4o")
            for m in session.messages
            if m.get("role") == "tool"
        )
        assert tool_entry[0]["tokens"] == raw_tool, "投影应等于原始发送值"

    def test_session_messages_not_mutated(self):
        """原始存储不被修改（可追溯）"""
        session = _session_with_long_tool(30000)
        original_content = session.messages[2]["content"]
        engine = _engine(session)
        engine.get_context_usage_snapshot(session=session, llm_config={"model": "gpt-4o", "max_tokens": 8000})
        assert session.messages[2]["content"] == original_content, "session.messages 不应被截断修改"

    def test_short_tool_result_no_prune(self):
        """短工具结果：pruned_tokens=0，投影=原始"""
        # 规范化层会过滤孤立结果，验证短结果时必须提供配对调用。
        session = _session_with_long_tool()
        session.messages[2]["content"] = "ok"
        engine = _engine(session)
        snap = engine.get_context_usage_snapshot(session=session, llm_config={"model": "gpt-4o", "max_tokens": 8000})
        assert snap["pruned_tokens"] == 0
        tool_entry = [b for b in snap["breakdown"] if b["key"] == "tool"]
        assert tool_entry[0]["tokens"] == per_message_tokens(session.messages[2], "gpt-4o")

    def test_empty_session_safe(self):
        """无会话：安全返回且含 pruned_tokens 键"""
        engine = _engine(None)
        snap = engine.get_context_usage_snapshot(session=None, llm_config=None)
        assert snap["pruned_tokens"] == 0
        assert snap["used_tokens"] == 0

    def test_fallback_prompt_build_passes_session_id(self):
        """兜底构建 system prompt 必须带 session_id（否则插件按主助手构建并污染缓存）"""
        session = _FakeSession([{"role": "user", "content": "hi"}], system_prompt="")
        engine = _engine(session)
        seen = {}

        class _Mgr:
            def get_agent_system_prompt(self, agent_name, is_subagent_call=False, extra_context=None):
                seen["agent"] = agent_name
                seen["ctx"] = dict(extra_context or {})
                return "SYS-OK"

            def get_agent_tools_schema(self, *a, **k):
                return []

        engine._get_agent_manager = lambda: _Mgr()
        snap = engine.get_context_usage_snapshot(session=session, llm_config={"model": "gpt-4o", "max_tokens": 8000})
        assert seen["ctx"].get("session_id") == "s2-test"
        assert session.system_prompt == "SYS-OK"
        assert snap["used_tokens"] > 0


@pytest.mark.parametrize("switch_during_warmup", [False, True])
def test_snapshot_prompt_cache_tracks_agent_through_first_send(switch_during_warmup):
    from plugins.context_pipeline.core.context.builder import ContextBudgetAllocator
    from plugins.session_backend.core.conversation.chat_session import ChatSession

    session = ChatSession(messages=[{"role": "user", "content": "问题"}])
    engine = _engine(session)
    calls = []

    class Manager(_FakeAgentMgr):
        def get_agent_system_prompt(self, agent_name, *, is_subagent_call, extra_context):
            calls.append(agent_name)
            if switch_during_warmup:
                engine._current_agent = "plan"
            return f"rules for {agent_name}"

    manager = Manager()
    engine._get_agent_manager = lambda: manager
    engine._conversation_core.context_builder = ContextBudgetAllocator(manager)
    snapshot = engine.get_context_usage_snapshot()
    if switch_during_warmup:
        assert not session.system_prompt
        assert not any(row["key"] == "system" for row in snapshot["breakdown"])
    else:
        assert session._system_prompt_agent == "build"
        assert engine._build_messages(session, engine._get_model_config())[0]["content"] == "rules for build"
        assert calls == ["build"]
        engine._current_agent = "plan"
    assert engine._build_messages(session, engine._get_model_config())[0]["content"] == "rules for plan"
    assert calls == ["build", "plan"]


def test_empty_live_history_keeps_only_the_preview_without_reusing_saved_usage():
    from types import SimpleNamespace

    session = _FakeSession([{"role": "user", "content": "旧历史" * 100}], system_prompt="rules")
    engine = _engine(session)
    saved = engine.get_context_usage_snapshot()
    partial = {"role": "assistant", "content": "在途正文"}
    worker = SimpleNamespace(session_id=session.session_id, context_preview=lambda: ([], partial))
    engine._conversation_executor = SimpleNamespace(_current_worker=worker)
    for _ in range(2):
        live = engine.get_context_usage_snapshot()
        assert {row["key"] for row in live["breakdown"]} == {"system", "assistant"}
        assert live["used_tokens"] == live["input_tokens"] + per_message_tokens(partial)
    engine._conversation_executor = None
    assert engine.get_context_usage_snapshot() == saved
