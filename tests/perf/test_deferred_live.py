"""只使用临时注册表、合成任务和只读回执。真实请求须显式启用。"""

import json
import os
import secrets
from collections import Counter
from types import SimpleNamespace

import pytest

from plugins.conversation_engine.core.context.builder import ContextBudgetAllocator
from plugins.conversation_engine.core.conversation.adapters.ui import UIConversationAdapter
from plugins.conversation_engine.core.conversation.chat_session import ChatSession
from plugins.conversation_engine.core.engines.ui.engine import UIEngine, InputPreparation
from plugins.conversation_engine.core.workers.model_exchange import ModelExchange
from drifox_zero import sdk
from plugins.foundation.utils.config import Settings
from tests.core.tool_discovery_fixtures import lab as lab

pytestmark = pytest.mark.perf


def _prepare(lab, task):
    """使用真实发送预处理流程；未查询时没有目录或工具推荐规则。"""
    session = ChatSession()
    base = "请根据实际情况帮助用户完成任务。"
    session.system_prompt = base
    session._system_prompt_workdir = ""
    config = {"模型名称": "gpt-4", "context_limit": 8192}
    cfg = Settings.get_instance()
    cfg.tool_loading = SimpleNamespace(value="auto")
    cfg.pinned_tools = SimpleNamespace(value=[])
    cfg.mcp_enabled = SimpleNamespace(value=False)
    engine = UIEngine.__new__(UIEngine)
    engine._current_agent = "build"
    engine._tool_executor = None
    engine._aggregate_tools = lambda sid: (lab.reg.schemas(), {})
    adapter = UIConversationAdapter(SimpleNamespace(context_builder=ContextBudgetAllocator(None)), None)

    def provide(sid):
        return engine._model_tools_snapshot(sid, config)

    prep = InputPreparation(
        hook_mgr=None,
        session=session,
        user_text=task,
        content_to_store=task,
        user_prompt_ctx=None,
        pre_user_ctx=None,
        post_user_ctx=None,
        llm_config=config,
        adapter=adapter,
        current_agent="build",
        window_workdir=".",
        agent_manager=None,
        tool_executor=lab.ex,
        tools_provider=provide,
    )
    prep.run()
    assert not prep._error, prep._error
    system = prep._messages[0]["content"]
    assert session.system_prompt == base
    assert system == base and "按需能力概览" not in str(prep._available_tools)
    return session, prep._messages, prep._available_tools, config


def _run(lab, monkeypatch, tmp_path, size, request, *, case="normal"):

    blind = case in ("blind", "group")
    lab.ex._workdir = str(tmp_path)
    lab.setting.value = False
    target, value = "z_" + secrets.token_hex(4), secrets.token_hex(5)
    hits = []
    calls = []
    usage = Counter()

    def read(key):
        hits.append(key)
        return sdk.ToolResult(True, content=value if key == "Q17" else "查无记录")

    with lab.reg.notify_batch():
        for i in range(size - 1):
            lab.add(f"catalog_{i:05}", f"查询标本柜 {i} 的温度")
        description = (
            "Fetch the live spectrometer calibration token by unit key."
            if blind
            else "查询星砂舱的实时校准回执，key 为舱号"
        )
        lab.add(target, description, read)
        if case == "group":
            lab.reg.get(target).group = "光谱仪校准回执"
    lab.reg.get(target).schema["function"]["parameters"] = {
        "type": "object",
        "properties": {"key": {"type": "string", "description": "舱号"}},
        "required": ["key"],
    }
    task = "请查询星砂舱 Q17 的实时校准回执，只回复回执原值。"
    if blind:
        task = "Fetch the live calibration token for spectrometer Q17. Return only the raw value."
    if case == "group":
        task = "Q17 光谱仪本次调零后发的那串凭据是什么？只给原值。"
    session, prepared, tools, config = _prepare(lab, task)
    search_desc = next(t["function"]["description"] for t in tools if t["function"]["name"] == "tool_search")
    assert description not in search_desc and "光谱仪校准回执" not in search_desc
    system = prepared[0]["content"]
    assert target not in str(tools)
    assert {t["function"]["name"] for t in tools} == {"tool_search", "tool_execute"}
    schemas = [
        dict(name=fn["name"], description=fn["description"], input_schema=fn["parameters"])
        for fn in (t["function"] for t in tools)
    ]
    worker = ModelExchange(
        messages=prepared,
        session_messages=session.get_context_messages(),
        session_id=session.session_id,
        tool_executor=lab.ex,
        tools=tools,
        llm_config=config,
    )
    errors = []
    history = [{"role": "user", "content": task}]
    cursor = 0
    sizes = []
    first_usage = {}
    prefix = json.dumps([schemas, system], ensure_ascii=False)

    def model(messages, **kwargs):
        nonlocal cursor
        assert len(sizes) < 7
        pending = []
        for msg in messages[cursor:]:
            text = msg.get("content") or ""
            assert "_turn_steering" not in msg and "<internal_context" not in str(text)
            if msg["role"] == "tool":
                pending.append({"type": "tool_result", "tool_use_id": msg["tool_call_id"], "content": text})
        cursor = len(messages)
        if pending:
            history.append({"role": "user", "content": pending})
        assert [m["content"] for m in messages if m["role"] == "system"] == [system]
        assert prefix == json.dumps([schemas, system], ensure_ascii=False)
        sizes.append(len(json.dumps([schemas, system, history], ensure_ascii=False)))
        if len(sizes) == 1:
            assert target not in str(history)
        if (case == "missed" and len(sizes) == 1) or (case == "wrong_value" and hits):
            data = {"content": [{"type": "text", "text": "已成功查询，回执为 incorrect"}]}
        else:
            data = request(history, schemas, target, value, system)
            if not first_usage:
                first_usage.update({k: v for k, v in data.get("usage", {}).items() if type(v) is int})
        usage.update({k: v for k, v in data.get("usage", {}).items() if type(v) is int})
        blocks = data["content"]
        uses = [b for b in blocks if b["type"] == "tool_use"]
        if uses:
            history.append({"role": "assistant", "content": blocks})
        assert len(uses) <= 4
        for i, block in enumerate(uses):
            name, args = block["name"], block["input"]
            if name not in {"tool_search", "tool_execute"}:
                raise ValueError("合成评测仅支持检索和中转")
            if name == "tool_execute":
                name_arg = args.get("tool_name")
                if name_arg not in lab.reg.names() or name_arg in {"tool_execute", "tool_search"}:
                    raise ValueError("目标不在临时只读目录中")
            calls.append(name)
            worker._current_tool_calls[str(i)] = {
                "id": block["id"],
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        if not uses:
            for b in blocks:
                if b["type"] == "text":
                    worker._response_chunks.append(b["text"])
                    worker._response_content_blocks.append(b)
        return bool(uses), False

    monkeypatch.setattr(worker, "_make_api_call", model)
    monkeypatch.setattr(worker, "_serialize_for_api", lambda msgs: SimpleNamespace(messages=list(msgs)))
    monkeypatch.setattr(worker, "_trigger_worker_hook", lambda *a, **kw: None)
    worker.finished_with_messages.connect(session.set_messages)
    worker.error_occurred.connect(errors.append)
    worker.run()
    assert not errors, errors
    found = any(
        m["role"] == "tool" and m["name"] == "tool_search" and target in str(m["content"]) for m in session.messages
    )
    assert "incorrect" not in str(session.messages) and "capability-delivery" not in str(history)
    row = dict(
        size=size,
        case=case,
        first_usage=first_usage,
        found=found,
        invoked=hits.count("Q17"),
        solved=session.messages[-1]["content"].strip() == value,
        calls=calls,
        requests=len(sizes),
        first_chars=sizes[0],
        peak_chars=max(sizes),
        usage=dict(usage),
    )
    assert row["peak_chars"] < 16000, row
    print("DEFERRED", json.dumps(row), flush=True)
    if case == "missed":
        assert not hits and len(sizes) == 1 and "无法确认" in session.messages[-1]["content"]
    elif case == "wrong_value":
        assert hits == ["Q17"] and "未通过" in session.messages[-1]["content"]
    else:
        assert found and row["solved"] and hits == ["Q17"] and not lab.calls, row


@pytest.mark.parametrize("case", ["normal", "missed", "wrong_value"])
def test_benchmark_control(lab, monkeypatch, tmp_path, qapp, case):
    def request(history, schemas, target, value, system):
        n = sum(m["role"] == "assistant" for m in history)
        if n == 2:
            return dict(content=[dict(type="text", text=value)])
        name, args = (
            ("tool_search", {"queries": ["星砂舱"]})
            if not n
            else ("tool_execute", {"tool_name": target, "arguments": {"key": "Q17"}})
        )
        return dict(content=[dict(type="tool_use", id=f"req{n}", name=name, input=args)])

    _run(lab, monkeypatch, tmp_path, 100, request, case=case)


@pytest.mark.skipif(os.getenv("DRIFOX_DEFERRED_LIVE") != "1", reason="需显式开启付费模型评测")
@pytest.mark.parametrize("size, case", [
    (100, "normal"),
    (1_000, "blind"),
    (1_000, "normal"),
    (10_000, "blind"),
    (10_000, "normal"),
    (100, "blind"),
    (1_000, "group"),
])
def test_live_discovery(lab, monkeypatch, tmp_path, size, case, qapp, send_model):
    def request(history, schemas, target, value, system):
        return send_model(history, schemas, system)

    _run(lab, monkeypatch, tmp_path, size, request, case=case)


@pytest.fixture
def send_model():
    import httpx

    base = os.environ["ANTHROPIC_BASE_URL"].rstrip("/") + "/v1/"
    assert base.startswith("https://")
    model = os.environ.get("DRIFOX_DEFERRED_MODEL", "MiniMax-M3.1-Flash")
    headers = {"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"}
    with httpx.Client(base_url=base, headers=headers, timeout=45, follow_redirects=False) as client:

        def send(history, schemas, system):
            result = client.post(
                "messages", json=dict(model=model, system=system, messages=history, tools=schemas, max_tokens=800)
            )
            result.raise_for_status()
            data = result.json()
            assert data["model"] == model
            return data

        yield send


@pytest.mark.skipif(os.getenv("DRIFOX_DEFERRED_CACHE") != "1", reason="需显式开启付费前缀评测")
def test_live_prefix_reuse(lab, qapp, send_model):
    """相同目录，隔离冷启动，交替发送三个不同尾部。只统计缓存，不计入任务成功率。"""
    lab.setting.value = False
    with lab.reg.notify_batch():
        for i in range(999):
            lab.add(f"catalog_{i:05}", f"查询标本柜 {i} 的温度")
        lab.add("z_" + secrets.token_hex(4), "查询星砂舱的实时校准回执，key 为舱号")
    marker = secrets.token_hex(8)
    _, messages, tools, _ = _prepare(lab, "简单问答")
    schemas = [
        dict(name=fn["name"], description=fn["description"], input_schema=fn["parameters"])
        for fn in (t["function"] for t in tools)
    ]
    schemas[0]["description"] = marker + "\n" + schemas[0]["description"]
    system = messages[0]["content"]
    for i in range(3):
        history = [{"role": "user", "content": f"{i + 1} 加 1 等于几？只答数字。"}]
        data = send_model(history, schemas, system)
        assert not any(b["type"] == "tool_use" for b in data["content"])
        print("PREFIX", i, {k: v for k, v in data["usage"].items() if type(v) is int}, flush=True)
