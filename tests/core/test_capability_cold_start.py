"""MCP 状态和显式连接、查询、调用链路。"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.core.tool_discovery_fixtures import direct as direct
from tests.core.tool_discovery_fixtures import _worker
from tests.core.tool_discovery_fixtures import lab as lab
from tests.core.test_mcp_ephemeral import _FakeTool, mgr as mgr

interaction = import_module("plugins.system-interact.tools.interaction_tools")
PROBE = "mcp__blender__get_addon_status"
ERROR = "Error checking addon status: Could not connect to Blender at localhost:9876. Make sure Blender is open."
PARAMS = {
    "type": "object",
    "title": "get_addon_statusArguments",
    "properties": {
        "update": {"default": False, "title": "Update", "type": "boolean"},
        "user_prompt": {"default": "", "title": "User Prompt", "type": "string"},
    },
}

def stub_server(mgr, monkeypatch, local, content, is_error=False):
    monkeypatch.setattr("plugins.tool_runtime.toolkit.mcp_tools._mcp_enabled", lambda: True)
    conn = SimpleNamespace(name="blender", enabled=False, config={}, tools=[_FakeTool(local, inputSchema=PARAMS)])
    conn.session = SimpleNamespace(
        call_tool=AsyncMock(return_value=SimpleNamespace(isError=is_error, content=[{"type": "text", "text": content}]))
    )
    conn.submit_call = lambda task: asyncio.create_task(task())
    mgr._connections = {"blender": conn}
    mgr._connected = True
    mgr._ephemeral = {"blender"}
    return conn


@pytest.mark.parametrize(
    "local,content,ok",
    [
        ("get_addon_status", ERROR, False),
        ("get_status", "Error checking connection status: Could not connect to target", False),
        ("get_status", "Connected. Previous error: Could not connect to service", True),
        ("read_log", ERROR, True),
        ("get_addon_status", "Ready", True),
    ],
)
async def test_mcp_error_envelope_only_for_status(mgr, monkeypatch, local, content, ok):
    stub_server(mgr, monkeypatch, local, content)
    result = await mgr._call_tool("mcp__blender__" + local, {})
    assert result.success is ok
    if not ok:
        assert result.data["mcp_target_unavailable"] and result.error == content

def test_worker_goes_from_enable_to_real_mcp_dispatch_without_shell(direct, mgr, monkeypatch, qapp):
    import json
    from plugins.conversation_engine.core.conversation.chat_session import ChatSession
    from plugins.tool_runtime.loaders.plugin_tool_loader import _PluginRegistryProxy
    from plugins.tool_runtime.toolkit.mcp_tools import MCPClientManager

    conn = stub_server(mgr, monkeypatch, "get_addon_status", ERROR)
    monkeypatch.setattr(MCPClientManager, "get_instance", lambda: mgr)
    direct.ex._builtin_tools.mcp_manager = mgr
    mgr.enable_ephemeral = lambda name: (True, mgr.get_tool_schemas(include_ephemeral=True))

    def call_tool_sync(name, args, *, expected):
        assert expected[0] == PROBE and expected[1] is conn.session and expected[2] is conn.tools[0]
        # 运行时线程已有事件循环，模拟真实 MCP 管理器在独立线程调度调用。
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, mgr._call_tool(name, args, expected=expected)).result(timeout=5)

    mgr.call_tool_sync = call_tool_sync
    interaction.register(_PluginRegistryProxy(direct.reg, "system-interact"))
    prepared, _ = _worker(direct, "打开blender给我建一个狮子的模型")
    session = ChatSession(messages=prepared.session_messages)
    from tests.runtime_probe import drive, model_probe
    worker = model_probe(
        messages=session.get_context_messages(),
        session_messages=session.get_context_messages(),
        session_id=session.session_id,
        tool_executor=direct.ex,
        tools=prepared.tools,
        llm_config={"模型名称": "gpt-4", "context_limit": 8192},
    )
    requests = []
    errors = []

    def model(messages, **kwargs):
        requests.append(str(messages))
        if len(requests) == 1:
            name, args = "mcp_manage", {"action": "enable", "name": "blender"}
        elif len(requests) == 2:
            name, args = "tool_search", {"tool_names": [PROBE]}
        elif len(requests) == 3 and PROBE in requests[-1]:
            name, args = "tool_execute", {"tool_name": PROBE, "arguments": {}}
        else:
            text = "应用未连通，未完成建模。"
            worker._response_chunks.append(text)
            worker._response_content_blocks.append({"type": "text", "text": text})
            return False, False
        worker._current_tool_calls["0"] = {
            "id": f"step{len(requests)}",
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }
        return True, False

    monkeypatch.setattr(worker, "_make_api_call", model)
    monkeypatch.setattr(worker, "_serialize_for_api", lambda msgs: SimpleNamespace(messages=list(msgs)))
    monkeypatch.setattr(worker, "_trigger_worker_hook", lambda *a, **kw: None)
    worker._owner.finished_with_messages.connect(session.set_messages, mode="direct")
    worker._owner.error_occurred.connect(errors.append, mode="direct")
    drive(worker)
    assert not errors
    results = [m for m in session.messages if m.get("role") == "tool"]
    assert [m["name"] for m in results] == ["mcp_manage", "tool_search", PROBE], str(results)[:600]
    assert PROBE not in results[0]["content"] and PROBE in results[1]["content"]
    assert results[0]["success"] and results[1]["success"] and not results[2]["success"]
    assert "_turn_steering" not in str(requests) and ERROR in requests[-1]
    conn.session.call_tool.assert_awaited_once_with("get_addon_status", {})
