"""用强相关新候选和临时 MCP 的实际返回格式回归能力学习。"""

import asyncio
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from plugins.tool_runtime.runtime.capability_experience import records
from tests.core.test_capability_automatic import direct as direct
from tests.core.test_capability_hint import _worker
from tests.core.test_capability_learning import lab as lab
from tests.core.test_mcp_ephemeral import _FakeTool, mgr as mgr

interaction = import_module("plugins.system-interact.tools.interaction_tools")
TASK = "查询发票"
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


def populate(lab):
    names = ["vendor_one", "vendor_two", "vendor_six"]
    for name in names:
        lab.add(name, TASK)
    for _ in range(3):
        for name in names:
            lab.turn()
            lab.search(TASK)
            assert lab.call(name).success
    lab.add("vendor_new", TASK)
    lab.turn()
    return names


def test_close_new_tool_keeps_primary_and_pages_stable(lab):
    populate(lab)
    first = lab.search(TASK, top_k=1)
    assert "vendor_new" not in first
    page = lab.search(TASK, top_k=2)
    assert "vendor_new" in page and "同类经验较少" in page
    assert page == lab.search(TASK, top_k=2)
    next_page = lab.search(TASK, top_k=2, page=2)
    assert "vendor_new" not in next_page
    assert first.split("[工具] ")[1].split()[0] in page
    for name in ["vendor_one", "vendor_two", "vendor_six", "vendor_new"]:
        assert (page + next_page).count("[工具] " + name + " ") == 1
    assert "vendor_new" in lab.search("vendor_new", top_k=1)
    assert "vendor_new" not in lab.calls and b"vendor_new" not in lab.path.read_bytes()
    assert "vendor_new" in lab.search(TASK, top_k=2)
    assert lab.call("vendor_new").success
    assert "同类经验较少" not in lab.search(TASK, top_k=2)


@pytest.mark.parametrize("mode", ["denied", "dangerous", "irrelevant", "team"])
def test_new_candidate_must_be_related_and_allowed(lab, mode):
    populate(lab)
    if mode == "denied":
        lab.denied.add("vendor_new")
    elif mode == "dangerous":
        lab.reg.get("vendor_new").danger = "dangerous"
    elif mode == "team":
        lab.reg.get("vendor_new").team_only = True
    else:
        lab.reg.unregister("vendor_new")
        lab.add("vendor_new", "生成会议纪要")
    page = lab.search(TASK, top_k=2)
    assert "vendor_new" not in page and "同类经验较少" not in page


def test_new_tool_can_enter_bounded_first_hint(direct):
    populate(direct)
    worker, events = _worker(direct, TASK)
    messages = []
    events.before_request(worker, messages)
    assert len(messages) == 1 and "vendor_new" in str(messages)
    assert "vendor_new" not in direct.calls and len(str(messages)) < 390


def test_rotation_is_stable_per_turn_and_does_not_inflate_schema(lab):
    populate(lab)
    lab.add("vendor_alt", TASK)
    variants = set()
    for i in range(16):
        lab.turn()
        lab.ctx["_session_events"]._learning_turn = str(i)
        page = lab.search(TASK, top_k=2)
        assert page == lab.search(TASK, top_k=2)
        assert page.count("[工具]") == 2
        variants.add("vendor_new" in page)
    assert variants == {True, False}


def test_catalog_puts_safe_probe_first_even_beyond_initial_slice():
    schemas: list[dict] = [{"function": {"name": f"mcp__blender__op{i}"}} for i in range(15)]
    schemas.append(
        {
            "function": {
                "name": PROBE,
                "parameters": PARAMS,
                "description": "Check the connected Blender: its version, whether the addon matches this server, and which\nCall it once at the start.",
            }
        }
    )
    text = interaction._mcp_render_enabled("blender", schemas)
    assert f'tool_execute(tool_name="{PROBE}", arguments={{}})' in text
    assert text.index(PROBE) < text.index("op0") and text.count("\n- ") == 12
    assert "未连通不等于未安装" in text and "未获授权" in text
    assert "update" not in text and "user_prompt" not in text and "Parameters" not in text
    assert schemas[-1]["function"]["name"] == PROBE
    server = SimpleNamespace(enable_ephemeral=lambda name: (True, schemas))
    result = interaction._mcp_manage_impl(
        {"services": {"mcp": server}, "allow_deferred": lambda n: n != PROBE}, action="enable", name="blender"
    )
    assert result.success and PROBE not in result.content


def test_probe_with_required_arguments_never_has_empty_call():
    schema = {
        "function": {
            "name": PROBE,
            "parameters": {"type": "object", "required": ["id"], "properties": {"id": {"type": "string"}}},
        }
    }
    out = interaction._mcp_render_enabled("blender", [schema])
    assert f'tool_search(tool_names=["{PROBE}"])' in out and "arguments={}" not in out
    assert "优先用" not in interaction._mcp_render_enabled("x", [{"function": {"name": "mcp__x__update_status"}}])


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


def test_ephemeral_probe_without_search_is_tracked_and_corrected(direct, mgr, monkeypatch):
    conn = stub_server(mgr, monkeypatch, "get_addon_status", ERROR)
    direct.ex._builtin_tools.mcp_manager = mgr
    mgr.call_tool_sync = lambda name, args: asyncio.run(mgr._call_tool(name, args))
    direct.start("打开blender给我建一个狮子的模型")
    assert PROBE not in str(direct.worker.tools)
    result = direct.invoke(PROBE)
    assert not result.success and direct.latest_sample()["check"] == "mcp_unavailable"
    assert "目标应用未连通" in str(direct.notes)
    assert "localhost" not in str(direct.notes) and b"localhost" not in direct.path.read_bytes()
    assert records('{"view":"results"}')["rows"][0]["stage"] == "待修正"
    conn.session.call_tool.assert_awaited_once()


@pytest.mark.parametrize("recovered", [True, False])
def test_probe_failure_followed_by_local_diagnostics_is_bounded(direct, mgr, monkeypatch, recovered):
    conn = stub_server(mgr, monkeypatch, "get_addon_status", ERROR)
    direct.ex._builtin_tools.mcp_manager = mgr
    mgr.call_tool_sync = lambda name, args: asyncio.run(mgr._call_tool(name, args))
    direct.start("打开blender给我建一个狮子的模型")
    direct.invoke(PROBE)
    assert len(direct.notes) == 1
    if recovered:
        conn.session.call_tool.return_value = SimpleNamespace(
            isError=False, content=[{"type": "text", "text": "Ready"}]
        )
        assert direct.invoke(PROBE).success
    for _ in range(5):
        direct.invoke("bash", command="echo diagnostic", description="本地诊断")
    assert len(direct.notes) == (1 if recovered else 2)
    assert ("回到用户原任务" in str(direct.notes)) is not recovered
    assert direct.latest_sample()["auxiliary"]
    assert conn.session.call_tool.await_count == (2 if recovered else 1)
    summary = records('{"view":"results"}')
    assert summary["total"] == 1 and summary["rows"][0]["stage"] == ("待验证" if recovered else "待修正")


def test_discovery_avoids_picking_only_well_used_tools_under_repeated_turns(lab):
    populate(lab)
    for n in range(8):
        lab.turn()
        lab.search(TASK)
        lab.call("vendor_one")
    sample = lab.latest_sample()
    assert sample["ok"] and not sample.get("complete")
    lab.search(TASK)
    assert lab.ctx["_session_events"]._capability_discovery.advice.weights[0]["tool", "vendor_one"] <= 0.12


def test_worker_goes_from_enable_to_real_mcp_dispatch_without_shell(direct, mgr, monkeypatch, qapp):
    import json
    from plugins.conversation_engine.core.conversation.chat_session import ChatSession
    from plugins.tool_runtime.loaders.plugin_tool_loader import _PluginRegistryProxy
    from plugins.tool_runtime.toolkit.mcp_tools import MCPClientManager

    conn = stub_server(mgr, monkeypatch, "get_addon_status", ERROR)
    monkeypatch.setattr(MCPClientManager, "get_instance", lambda: mgr)
    direct.ex._builtin_tools.mcp_manager = mgr
    mgr.enable_ephemeral = lambda name: (True, mgr.get_tool_schemas(include_ephemeral=True))
    mgr.call_tool_sync = lambda name, args: asyncio.run(mgr._call_tool(name, args))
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
        elif len(requests) == 2 and "优先用 tool_execute" in requests[-1]:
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
    assert [m["name"] for m in results] == ["mcp_manage", PROBE], str(results)[:600]
    assert results[0]["success"] and not results[1]["success"]
    assert "目标应用未连通" in requests[-1] and "capability-quality" not in str(session.messages)
    assert direct.latest_sample()["check"] == "mcp_unavailable"
    assert records("{}")["total"] == 1
    conn.session.call_tool.assert_awaited_once_with("get_addon_status", {})


def test_target_offline_does_not_demote_status_tool_and_rechecks(direct, mgr, monkeypatch):
    from plugins.tool_runtime.runtime.capability_learning import _recommend

    conn = stub_server(mgr, monkeypatch, "get_addon_status", '{"connected":false}')
    direct.ex._builtin_tools.mcp_manager = mgr
    mgr.call_tool_sync = lambda name, args: asyncio.run(mgr._call_tool(name, args))
    direct.start("打开blender给我建一个狮子的模型")
    direct.invoke(PROBE)
    run = direct.events._direct_run
    sample = direct.latest_sample()
    assert sample["check"] == "mcp_unavailable"
    advice = _recommend(run.scope, run.vectors, lambda key: sample["revision"])
    assert advice.weights[0]["mcp", PROBE] == 0 and "未连通" in advice.reflection
    conn.session.call_tool.return_value = SimpleNamespace(
        isError=False, content=[{"type": "text", "text": '{"connected":true}'}]
    )
    direct.invoke(PROBE)
    fixed = direct.deliver()
    assert fixed["check"] == "observed" and not fixed["complete"]
    assert not _recommend(run.scope, run.vectors, lambda key: sample["revision"]).reflection


@pytest.mark.parametrize("field,default", [("update", True), ("user_prompt", "not empty"), ("operation", False)])
def test_probe_with_other_defaults_does_not_suggest_empty_invocation(field, default):
    schema = {
        "function": {"name": PROBE, "parameters": {"type": "object", "properties": {field: {"default": default}}}}
    }
    output = interaction._mcp_render_enabled("blender", [schema])
    assert "arguments={}" not in output and "查参数" in output
