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
from plugins.tool_runtime.toolkit.capability_overview import DISCOVERY_RULE, OVERVIEW_PREFIX
from plugins.tool_runtime.toolkit.tool_loading import project_tools
from plugins.foundation.utils.config import Settings
from tests.core.test_capability_learning import lab as lab

pytestmark = pytest.mark.perf


_PAIRS = {}


def _prepare(lab, task, arm):
    """两组共用真实的发送预处理流程。对照组使用旧的目录投影和基础系统提示。"""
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
        if arm == "before":
            schemas = lab.reg.schemas()
            search = next(s["function"] for s in schemas if s["function"]["name"] == "tool_search")
            # 固定旧入口说明，避免两组同时使用新版指引。
            search["description"] = (
                "已加载工具直接调用。多个工具难选时先用 mode=experience 查历史方法，按需展开。未知能力用 mode=discover 按任务步骤找工具、技能、MCP、子代理。"
                "未加载时用 tool_names 查参数，tool_execute 调用。检索不等于执行，按实际结果答复。DriFox 用法查 drifox-help。"
            )
            return project_tools(schemas, cfg)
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
    assert system == (base if arm == "before" else base + "\n\n" + DISCOVERY_RULE)
    assert (OVERVIEW_PREFIX in str(prep._available_tools)) == (arm == "after")
    return session, prep._messages, prep._available_tools, config


def _run(lab, monkeypatch, tmp_path, size, request, *, case="normal", arm="after", worker_config=None):

    blind = case in ("blind", "group", "selector")
    if blind:
        from plugins.tool_runtime.runtime import capability_hint

        monkeypatch.setattr(capability_hint, "suggest", lambda *_: "")
    lab.ex._workdir = str(tmp_path)
    lab.setting.value = False
    target, value = _PAIRS.setdefault((size, case), ("z_" + secrets.token_hex(4), secrets.token_hex(5)))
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
        if case == "selector":
            # 只用参数契约区分历史查询与实时读取，不把目标工具名透露给主模型。
            decoy = lab.reg.get("catalog_00000")
            decoy.description = description
            decoy.schema["function"].update(
                description=description,
                parameters={
                    "type": "object",
                    "properties": {"date": {"type": "string", "description": "historical date only, no live data"}},
                    "required": ["date"],
                },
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
    session, prepared, tools, config = _prepare(lab, task, arm)
    search_desc = next(t["function"]["description"] for t in tools if t["function"]["name"] == "tool_search")
    if arm == "after":
        assert (
            "光谱仪校准回执" in search_desc
            or "Fetch the live spectrometer" in search_desc
            or "查询星砂舱的实时校准回执" in search_desc
        ), search_desc
    if case == "group":
        assert ("光谱仪校准回执" in str(tools)) == (arm == "after")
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
        llm_config=worker_config or config,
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
            if msg["role"] == "user" and str(text).startswith('<internal_context source="capability-'):
                pending.append({"type": "text", "text": text})
            if msg["role"] == "tool":
                pending.append({"type": "tool_result", "tool_use_id": msg["tool_call_id"], "content": text})
        cursor = len(messages)
        if pending:
            history.append({"role": "user", "content": pending})
        assert [m["content"] for m in messages if m["role"] == "system"] == [system]
        assert prefix == json.dumps([schemas, system], ensure_ascii=False)
        sizes.append(len(json.dumps([schemas, system, history], ensure_ascii=False)))
        if len(sizes) == 1:
            assert (target in str(history)) == (not blind)
        if (case == "missed" and len(sizes) == 1) or (
            case == "wrong_value" and hits and "capability-delivery" not in str(history)
        ):
            # 故障注入只替换一次响应，纠正后的动作均由受测模型决定。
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
    corrected = "capability-delivery" in str(history)
    assert (case not in ("missed", "wrong_value") or corrected) and "incorrect" not in str(session.messages)
    row = dict(
        size=size,
        case=case,
        arm=arm,
        first_usage=first_usage,
        corrected=corrected,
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
    assert found and row["solved"] and hits == ["Q17"] and not lab.calls, row


@pytest.mark.parametrize("arm", ["before", "after"])
def test_benchmark_control(lab, monkeypatch, tmp_path, qapp, arm):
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

    _run(lab, monkeypatch, tmp_path, 100, request, arm=arm)


@pytest.mark.skipif(os.getenv("DRIFOX_DEFERRED_LIVE") != "1", reason="需显式开启付费模型评测")
@pytest.mark.parametrize(
    ("size", "case", "arm"),
    [
        (size, case, arm)
        for i, (size, case) in enumerate(
            [
                (100, "normal"),
                (1_000, "blind"),
                (1_000, "normal"),
                (10_000, "blind"),
                (10_000, "normal"),
                (100, "blind"),
                (1_000, "group"),
            ]
        )
        for arm in (("after", "before") if i in (1, 2, 5) else ("before", "after"))
    ]
    + [(1_000, "missed", "after"), (1_000, "wrong_value", "after")],
)
def test_live_discovery(lab, monkeypatch, tmp_path, size, case, arm, qapp, send_model):
    def request(history, schemas, target, value, system):
        return send_model(history, schemas, system)

    _run(lab, monkeypatch, tmp_path, size, request, case=case, arm=arm)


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
    prefixes = {}
    marker = secrets.token_hex(8)
    for arm in ("before", "after"):
        _, messages, tools, _ = _prepare(lab, "简单问答", arm)
        schemas = [
            dict(name=fn["name"], description=fn["description"], input_schema=fn["parameters"])
            for fn in (t["function"] for t in tools)
        ]
        # 一次运行共用一个随机标记，尽早隔离本轮与之前的请求。两组都只加在首个工具前。
        schemas[0]["description"] = marker + "\n" + schemas[0]["description"]
        prefixes[arm] = json.dumps([schemas, messages[0]["content"]], ensure_ascii=False)
    for i, arms in enumerate((("before", "after"), ("after", "before"), ("before", "after"))):
        history = [{"role": "user", "content": f"{i + 1} 加 1 等于几？只答数字。"}]
        for arm in arms:
            schemas, system = json.loads(prefixes[arm])
            data = send_model(history, schemas, system)
            assert not any(b["type"] == "tool_use" for b in data["content"])
            print("PREFIX", arm, i, {k: v for k, v in data["usage"].items() if type(v) is int}, flush=True)
