"""检索与执行串联，所有观测来自隔离数据目录和真实执行器。"""

from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.conversation_engine.core.conversation.chat_session import ChatSession
import plugins.tool_runtime.toolkit
from drifox_zero import sdk
from plugins.tool_runtime.loaders.plugin_tool_loader import _PluginRegistryProxy
from plugins.tool_runtime.toolkit.registry import ToolRegistry
from plugins.foundation.utils.config import Settings
from plugins.assistant_hub.tools import tool_search_tools as search
from tests.core.test_tool_executor_plugin_dispatch import _new_executor
from plugins.conversation_engine.session_events import TurnEvents
from plugins.tool_runtime.toolkit.tool_loading import project_tools


@pytest.fixture
def lab(tmp_path, monkeypatch):
    cfg = SimpleNamespace(ai_capability_management=SimpleNamespace(value=True))
    monkeypatch.setattr(Settings, "get_instance", lambda: cfg)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(plugins.tool_runtime.toolkit, "_plugin_tools_loaded", True)
    reg = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", reg)
    monkeypatch.setattr(search, "ToolRegistry", ToolRegistry, raising=False)
    monkeypatch.setattr(search, "normalize_tool_name", lambda s: s)
    search.register(_PluginRegistryProxy(reg, "assistant_hub"))
    state = SimpleNamespace(reg=reg, setting=cfg.ai_capability_management, failed=set(), calls=[], denied=set())
    state.ex = _new_executor()
    state.ex._denied_tools_for_call = lambda *a: state.denied

    def add(name, desc, impl=None):
        def run(tool_ctx, **kw):
            state.calls.append(name)
            return sdk.ToolResult(name not in state.failed, content="sensitive-result")

        fn = {"name": name, "description": desc, "parameters": {"type": "object"}}
        assert reg.register(
            name,
            {"type": "function", "function": fn},
            impl=impl or run,
            description=desc,
            danger="safe",
            source="plugin:test",
        )

    def turn(sid="session-A", agent="assistant"):
        state.ctx = {
            "session_id": sid,
            "agent_name": agent,
            "_session_events": SimpleNamespace(sid=sid, state={}, closed=False),
        }

    def call(tool, **args):
        return state.ex.execute(tool, args, hook_context=state.ctx)

    def discover(*queries, **kw):
        result = call("tool_search", mode="discover", queries=list(queries), **kw)
        assert result.success, result.error
        return result.content

    state.add = add
    state.turn = turn
    state.call = call
    state.search = discover
    turn()
    yield state
    search._local_index.cache_clear()
    search._dynamic_index.cache_clear()


def _ssh(lab):
    lab.add("ssh_remove_connection", "删除一个已保存的 SSH 连接")
    lab.add("ssh_disconnect", "关闭 SSH 连接或端口转发")
    lab.add("ssh_list_connections", "列出已保存的 SSH 连接", lambda: sdk.ToolResult(True, content="110"))
    lab.add("ssh_connect", "建立 SSH 连接并加入连接池", lambda name: sdk.ToolResult(True, content="已连接 " + name))
    entry = lab.reg.get("ssh_connect")
    entry.schema["function"]["parameters"]["properties"] = {"name": {"type": "string"}}
    entry.danger = "dangerous"
    lab.add("bash", "执行终端命令")


def _worker(lab, text="帮我找到上周应该报销的那张票", sid="sid"):
    session = ChatSession()
    session.session_id = sid
    session.add_user_message(text, _turn_id="turn")
    cfg = SimpleNamespace(tool_loading=SimpleNamespace(value="auto"), pinned_tools=SimpleNamespace(value=[]))
    worker = SimpleNamespace(
        session_messages=session.messages,
        tool_executor=lab.ex,
        tools=project_tools(lab.reg.schemas(), cfg),
        _append_to_api_cache=Mock(),
    )
    return worker, TurnEvents(sid)


@pytest.fixture
def direct(lab, tmp_path):
    lab.ex._workdir = str(tmp_path)
    lab.ex._current_agent_name = lambda *_: "assistant"
    for name in ("file_tools", "terminal_tools"):
        import_module("plugins.system-core.tools." + name).register(_PluginRegistryProxy(lab.reg, "system-core"))

    def start(text):
        lab.turn()
        lab.events = lab.ctx["_session_events"] = TurnEvents("session-A")
        lab.session = ChatSession()
        lab.session.add_user_message(text, _turn_id="turn")
        lab.worker = SimpleNamespace(
            session_messages=lab.session.messages,
            tool_executor=lab.ex,
            tools=lab.reg.schemas(),
            _append_to_api_cache=Mock(),
        )
        lab.notes = []
        lab.events.before_request(lab.worker, lab.notes)

    def invoke(tool, **args):
        cid = f"private-call-{len(lab.session.messages)}"
        result = lab.ex.execute(tool, args, call_id=cid, hook_context=lab.ctx)
        lab.session.messages.append({"role": "tool", "tool_call_id": cid, "name": tool, "content": "private-result"})
        lab.events.before_request(lab.worker, lab.notes)
        return result

    lab.start, lab.invoke = start, invoke
    return lab
