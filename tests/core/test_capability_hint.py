"""首轮工具提示与异步标题推荐。只注册合成工具，不建连、不访问用户配置。"""

import json
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.conversation_engine.core.conversation.chat_session import ChatSession
from plugins.tool_runtime.runtime import capability_hint as hints
from drifox_zero import sdk
from plugins.conversation_engine.session_events import TurnEvents
from plugins.tool_runtime.toolkit.tool_loading import project_tools
from tests.core.test_capability_learning import lab as lab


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


@pytest.mark.parametrize("query", ["连接下110服务器", "ssh 连接服务器", "登陆生产服务器", "connect to server 110"])
def test_login_ranked_ahead_of_management_even_without_ssh_keyword(lab, query):
    _ssh(lab)
    for result in (lab.search(query), lab.call("tool_search", queries=[query]).content):
        assert result.index("ssh_connect") < result.index("ssh_list_connections")
        assert "ssh_remove_connection" not in result and "ssh_disconnect" not in result
    assert "ssh_remove_connection" in lab.search("删除已保存的 SSH 连接", top_k=1)
    assert "ssh_disconnect" in lab.search("断开 ssh 连接", top_k=1)
    assert "ssh_" not in lab.search("连接 MCP 服务器")


def test_local_hint_precedes_first_request_without_changing_snapshot(lab):
    for i in range(80):
        lab.add(f"aaa_{i}", "其他应用工具")
    _ssh(lab)
    worker, events = _worker(lab, "连接下110服务器")
    before = json.dumps(worker.tools)
    assert "ssh_connect" not in before
    messages = []
    events.before_request(worker, messages)
    note = messages[0]["content"]
    assert note.index("ssh_list_connections") < note.index("ssh_connect")
    assert 'tool_execute(tool_name="ssh_connect"' in note and "ssh_remove" not in note
    assert "110" not in note and len(note) < 350
    assert json.dumps(worker.tools) == before and not lab.calls
    job = hints.title_job(events.sid, worker.session_messages)
    assert job
    job(["ssh 连接服务器"])
    events.before_request(worker, messages)
    assert len(messages) == 1 and worker._append_to_api_cache.call_count == 1
    events.emit("finish")
    assert (events.sid, "turn") not in hints._pending


@pytest.mark.parametrize(
    "text", ["不要连接服务器", "检查语言服务器连接", "连接 MCP 服务器", "解释SSH密钥的用法", "你好"]
)
def test_unrelated_or_negated_requests_get_no_ssh_route(lab, text):
    _ssh(lab)
    worker, events = _worker(lab, text)
    assert "ssh_" not in hints.suggest(worker, events)


def test_same_title_call_resolves_only_live_tools_between_requests(lab, monkeypatch):
    lab.add("receipts", "查询发票")
    lab.add("hidden", "查询发票")
    worker, events = _worker(lab)
    messages = []
    events.before_request(worker, messages)
    assert not messages
    title = import_module("plugins.system-title-generator.ui.generator")
    complete = Mock(
        return_value=json.dumps({"topic_summary": "处理票据", "tool_queries": ["查询发票", "bad-instruction-xyz", 42]})
    )
    ctrl = title._TitleController({"model.complete": complete})
    emitted = Mock()
    monkeypatch.setattr(ctrl, "_emit", emitted)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(ctrl._generate, "window", events.sid, worker.session_messages, "fallback", "title-model").result()
    assert complete.call_count == 1 and "tool_queries" in complete.call_args.args[0]
    emitted.assert_called_once_with("window", "sid", "处理票据")
    other, other_events = _worker(lab, sid="other")
    assert not hints.suggest(other, other_events)
    lab.denied.add("hidden")
    events.before_request(worker, messages)
    events.before_request(worker, messages)
    assert len(messages) == 1 and len(str(messages)) < 380
    assert "receipts" in str(messages) and "bad-instruction" not in str(messages) and "hidden" not in str(messages)
    worker._append_to_api_cache.assert_called_once_with(messages)
    assert "receipts" not in str(worker.session_messages) and not lab.calls


@pytest.mark.parametrize("case", ["abort", "interject", "expire", "unload", "denied", "restricted"])
def test_late_title_cannot_target_another_turn_or_bypass_visibility(lab, case, monkeypatch):
    lab.add("receipts", "查询发票")
    worker, events = _worker(lab)
    assert not hints.suggest(worker, events)
    job = hints.title_job(events.sid, worker.session_messages)
    assert job
    if case == "abort":
        events.emit("abort")
    job(["查询发票"])
    if case == "interject":
        worker.session_messages.append({"role": "user", "_turn_id": "new", "content": "新任务"})
    elif case == "expire":
        now = hints.time.monotonic()
        monkeypatch.setattr(hints.time, "monotonic", lambda: now + 121)
    elif case == "unload":
        lab.reg.unregister("receipts")
    elif case == "denied":
        lab.denied.add("receipts")
    elif case == "restricted":
        events.allowed_tools = {"bash"}
    assert not hints.suggest(worker, events)
    events.emit("finish")


def test_worker_discovers_then_forwards_saved_connection_without_shell(lab, tmp_path, monkeypatch, qapp):

    _ssh(lab)
    lab.ex._workdir = str(tmp_path)
    prepared, _ = _worker(lab, "连接下110服务器")
    session = ChatSession(messages=prepared.session_messages)
    from tests.runtime_probe import drive, model_probe
    worker = model_probe(
        messages=session.get_context_messages(),
        session_messages=session.get_context_messages(),
        session_id=session.session_id,
        tool_executor=lab.ex,
        tools=prepared.tools,
        llm_config={"模型名称": "gpt-4", "context_limit": 8192},
    )
    requests = []
    errors = []

    def model(messages, **kwargs):
        requests.append([m.get("content") for m in messages if "capability-discovery" in str(m.get("content"))])
        step = len(requests)
        if step == 1 and "ssh_list_connections" in str(requests[0]):
            params = {"tool_name": "ssh_list_connections"}
        elif step == 2 and "ssh_connect" in str(requests[0]) and messages[-1].get("content") == "110":
            params = {"tool_name": "ssh_connect", "arguments": {"name": "110"}}
        else:
            worker._response_chunks.append("完成")
            worker._response_content_blocks.append({"type": "text", "text": "完成"})
            return False, False
        worker._current_tool_calls["0"] = {
            "id": f"c{step}",
            "type": "function",
            "function": {"name": "tool_execute", "arguments": json.dumps(params)},
        }
        return True, False

    monkeypatch.setattr(worker, "_make_api_call", model)
    monkeypatch.setattr(worker, "_serialize_for_api", lambda msgs: SimpleNamespace(messages=list(msgs)))
    monkeypatch.setattr(worker, "_trigger_worker_hook", lambda *a, **kw: None)
    worker._owner.finished_with_messages.connect(session.set_messages, mode="direct")
    worker._owner.error_occurred.connect(errors.append, mode="direct")
    drive(worker)
    assert not errors
    assert len(requests) == 3 and all(len(r) == 1 for r in requests)
    assert [m["content"] for m in session.messages if m["role"] == "tool"] == ["110", "已连接 110"]
    assert "capability-discovery" not in str(session.messages) and not lab.calls
    status = lab.latest_sample()
    assert status["delivered"] and status["ok"] and not status["complete"] and "rating" not in status
