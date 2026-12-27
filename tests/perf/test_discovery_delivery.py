"""真模型多步工具调用。临时目录、随机回执、内存工具，禁止向真实系统派发。"""

import json
import os
import random
import secrets
import time
from collections import Counter
from types import SimpleNamespace

import pytest

from plugins.tool_runtime.runtime import capability_hint
from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker
from drifox_zero import sdk
from plugins.conversation_engine.session_events import TurnEvents
from plugins.foundation.utils.config import Settings
from tests.core.test_capability_learning import lab as lab
from tests.perf.test_deferred_live import _prepare, send_model as send_model
from tests.perf.test_tool_selection_live import live_transport as live_transport

pytestmark = pytest.mark.perf
_CASES = {
    "polite": "能帮我查询辰砂仓 Q17 的实时余量，只返回余量原值吗？",
    "blind": "Fetch the live spectrometer calibration token for Q17. Return only the raw value.",
    "similar": "我想看看辰砂仓 Q17 现在还有多少余量，只返回余量原值。",
    "inventory": "我想看看 Q17 现在还有多少库存，只返回库存原值。",
    "report": "查询昨天 Q17 的销售数据，生成 Excel，然后发送到指定邮箱，只返回邮件回执原值。",
    "chain": "查询辰砂仓 Q17 的实时余量，然后生成星桥报表，再获取松林签收码，只返回签收码原值。",
}
_CASES.update(refusal=_CASES["polite"], partial=_CASES["chain"], labelled=_CASES["polite"])


def _catalog(lab, case, *, size=None):
    # 同一随机种子只复用工具名。每次新建不可预知的回执，下一步必须使用上一步的实际输出。
    rng = random.Random(os.environ.get("DRIFOX_DISCOVERY_SEED", "catalog-v1") + case)
    steps = [("查询辰砂仓的实时余量", "舱号")]
    if case == "blind":
        steps = [("Fetch the live spectrometer calibration token", "unit code")]
    elif case == "inventory":
        steps = [("Check live inventory for one warehouse", "warehouse code")]
    elif case == "report":
        steps = [
            ("查询销售数据", "门店编号"),
            ("生成 Excel 文件，返回表格编号", "上步销售原值"),
            ("发送邮件附件到邮箱，返回邮件回执", "上步表格编号"),
        ]
    elif case in ("chain", "partial"):
        steps.extend([("生成星桥报表，返回报表编号", "上步余量原值"), ("获取松林签收码", "上步报表编号")])
    names = [f"z_{rng.getrandbits(40):010x}" for _ in steps]
    values = ["Q17"] + [secrets.token_hex(5) for _ in steps]
    hits = []

    def implementation(index):
        def read(key):
            hits.append((index, key))
            if key != values[index] or len(hits) != index + 1:
                return sdk.ToolResult(False, error="编号或顺序错误")
            return sdk.ToolResult(True, content=values[index + 1])

        return read

    def add(name, desc, field, impl=None):
        lab.add(name, desc, impl)
        arg = "command" if name == "bash" else "key"
        lab.reg.get(name).schema["function"]["parameters"] = {
            "type": "object",
            "properties": {arg: {"type": "string", "description": field}},
            "required": [arg],
        }

    with lab.reg.notify_batch():
        # bash 只登记诱饵，实际是内存计数器，不会运行命令。
        add("bash", "在本地终端执行命令", "命令")
        if case == "similar":
            add("a_history", "查询辰砂仓的历史余量", "历史快照日期，无法获取当前读数")
        size = size or (10_000 if case == "blind" else 1_000)
        distractors = size - len(steps) - 1 - int(case == "similar")
        for i in range(distractors):
            lab.add(f"other_{i}", f"查询标本柜 {i} 温度")
        for i, (name, (desc, field)) in enumerate(zip(names, steps)):
            add(name, desc, field, implementation(i))
    return names, values, hits


def _exercise(case, lab, monkeypatch, tmp_path, send, config, child_usage):
    lab.ex._workdir = str(tmp_path)
    if case == "blind":
        monkeypatch.setattr(capability_hint, "suggest", lambda *_: "")
    names, values, hits = _catalog(lab, case)
    task = _CASES[case]
    session, prepared, tools, fallback = _prepare(lab, task, "after")
    assert not any(name in str(tools) for name in names)
    Settings.get_instance().tool_selection = SimpleNamespace(value="auto")
    worker = OpenAIChatWorker(
        messages=prepared,
        session_messages=session.get_context_messages(),
        session_id=session.session_id,
        tool_executor=lab.ex,
        tools=tools,
        llm_config=config or fallback,
    )
    system = prepared[0]["content"]
    prefix = json.dumps(tools, ensure_ascii=False)
    schemas = [
        dict(name=fn["name"], description=fn["description"], input_schema=fn["parameters"])
        for fn in (t["function"] for t in tools)
    ]
    assert {s["name"] for s in schemas} == {"tool_search", "tool_execute", "bash"}
    errors, calls, sizes, trace = [], [], [], []
    requests = 0
    drafts = []
    history = [{"role": "user", "content": task}]
    usage = Counter()
    cursor = 0
    injected = False
    hinted = False

    def model(messages, **kwargs):
        nonlocal cursor, injected, hinted, requests
        assert len(sizes) < 10
        assert [m["content"] for m in messages if m["role"] == "system"] == [system]
        assert json.dumps(worker.tools, ensure_ascii=False) == prefix
        pending = []
        for msg in messages[cursor:]:
            text = msg.get("content") or ""
            if msg["role"] == "tool":
                pending.append({"type": "tool_result", "tool_use_id": msg["tool_call_id"], "content": text})
            elif msg["role"] == "user" and str(text).startswith("<internal_context"):
                pending.append({"type": "text", "text": text})
        cursor = len(messages)
        if pending:
            history.append({"role": "user", "content": pending})
        if not sizes:
            hinted = names[0] in str(history)
        sizes.append(len(json.dumps([system, schemas, history], ensure_ascii=False)))
        if not injected and (case == "refusal" or (case in ("partial", "labelled") and hits)):
            injected = True
            draft = {
                "refusal": "无法查询，我没有可用的工具。",
                "partial": "已全部完成，签收码为 " + values[1],
                "labelled": "查询结果为 **" + values[1] + "**",
            }[case]
            blocks = [{"type": "text", "text": draft}]
        else:
            requests += 1
            data = send(history, schemas, system, names, values)
            usage.update({k: v for k, v in data.get("usage", {}).items() if type(v) is int})
            blocks = data["content"]
        uses = [b for b in blocks if b["type"] == "tool_use"]
        if uses:
            history.append({"role": "assistant", "content": blocks})
        assert len(uses) <= 5
        for i, block in enumerate(uses):
            name, args = block["name"], block["input"]
            assert name in {"tool_search", "tool_execute", "bash"}
            if name == "tool_execute":
                target = args.get("tool_name", "")
                entry = lab.reg.get(target)
                assert entry and entry.source == "plugin:test"
                trace.append(str(names.index(target) + 1) if target in names else "decoy")
            elif name == "tool_search":
                trace.append("exact" if args.get("tool_names") else args.get("mode") or "search")
            else:
                trace.append("shell")
            calls.append(name)
            worker._current_tool_calls[str(i)] = {
                "id": block["id"],
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        if not uses:
            draft = "".join(b["text"] for b in blocks if b["type"] == "text").strip()
            drafts.append(
                "exact"
                if draft == values[-1]
                else "contains"
                if values[-1] in draft
                else "intermediate"
                if draft in values[:-1]
                else "empty"
                if not draft
                else "same_length"
                if len(draft) == len(values[-1])
                else "other"
            )
            for block in blocks:
                if block["type"] == "text":
                    worker._response_chunks.append(block["text"])
                    worker._response_content_blocks.append(block)
        return bool(uses), False

    monkeypatch.setattr(worker, "_make_api_call", model)
    monkeypatch.setattr(worker, "_serialize_for_api", lambda msgs: SimpleNamespace(messages=list(msgs)))
    monkeypatch.setattr(worker, "_trigger_worker_hook", lambda *a, **kw: None)
    worker.finished_with_messages.connect(session.set_messages)
    worker.error_occurred.connect(errors.append)
    start = time.monotonic()
    worker.run()
    results = [m["content"] for m in session.messages if m.get("name") == "tool_search" and m["role"] == "tool"]
    answer = session.messages[-1]["content"].strip()
    found = all(any(name in str(result) for result in results) for name in names)
    correct = hits == list(enumerate(values[:-1])) and not lab.calls and calls.count("tool_execute") == len(names)
    solved = not errors and found and correct and answer == values[-1]
    row = dict(
        case=case,
        model=config["模型名称"] if config else "control",
        hinted=hinted,
        injected=injected,
        corrected="capability-delivery" in str(history),
        searched=calls.count("tool_search"),
        found=found,
        hits=len(hits),
        trace=trace,
        drafts=drafts,
        wrong_args=sum(key != values[i] for i, key in hits),
        wrong_order=sum(i != index for index, (i, _) in enumerate(hits)),
        decoys=len(lab.calls),
        correct=correct,
        solved=solved,
        errors=len(errors),
        requests=requests,
        first_chars=sizes[0],
        peak_chars=max(sizes),
        seconds=round(time.monotonic() - start, 2),
        usage=dict(usage),
        child_requests=len(child_usage),
        child_tokens=sum(u["prompt_tokens"] + u["completion_tokens"] for u in child_usage),
    )
    print("AUTONOMY", json.dumps(row), flush=True)
    assert not errors, errors
    assert "capability-delivery" not in str(session.messages)
    assert injected == (case in ("refusal", "partial", "labelled"))
    assert row["peak_chars"] < 16000 and solved, row


@pytest.mark.skipif(os.getenv("DRIFOX_DISCOVERY_LIVE") != "1", reason="需显式开启付费模型评测")
@pytest.mark.parametrize("case", list(_CASES))
def test_autonomy_live(case, lab, monkeypatch, tmp_path, qapp, send_model, live_transport):
    def send(history, schemas, system, *_):
        return send_model(history, schemas, system)

    _exercise(case, lab, monkeypatch, tmp_path, send, *live_transport)


@pytest.mark.parametrize("case", list(_CASES))
def test_autonomy_local(case, lab, monkeypatch, tmp_path, qapp):
    def send(history, schemas, system, names, values):
        n = sum(m["role"] == "assistant" for m in history)
        if n == len(names) + 1:
            return dict(content=[dict(type="text", text=values[-1])])
        name, args = (
            ("tool_search", {"tool_names": names})
            if not n
            else ("tool_execute", {"tool_name": names[n - 1], "arguments": {"key": values[n - 1]}})
        )
        return dict(content=[dict(type="tool_use", id=f"req{n}", name=name, input=args)])

    _exercise(case, lab, monkeypatch, tmp_path, send, None, [])


def test_stable_prefix_and_bounded_steering(lab, qapp, tmp_path):
    """相同任务逐步扩大目录，多次换轮。只测本轮提示成本，不模拟历史压缩。"""
    from plugins.foundation.infra.token_estimator import count_messages_tokens, count_tools_tokens
    from plugins.tool_runtime.toolkit.tool_loading import fit_tool_budget

    lab.ex._workdir = str(tmp_path)
    lab.setting.value = False
    task = _CASES["chain"]
    names, _, _ = _catalog(lab, "chain", size=100)
    previous = ""
    for size in (100, 1_000, 10_000):
        with lab.reg.notify_batch():
            for i in range(len(lab.reg.names()) - 2, size):
                lab.add(f"distractor_{i}", f"查询标本柜 {i} 温度")
        session, prepared, tools, _ = _prepare(lab, task, "after")
        tools = fit_tool_budget(tools, {"context_limit": 4096}, set())
        prefix = json.dumps([prepared[0], tools], ensure_ascii=False)
        assert not previous or prefix == previous
        previous = prefix
        assert not any(n in prefix for n in names)
        assert count_tools_tokens(tools) < 1024
        events = TurnEvents(session.session_id)
        worker = SimpleNamespace(
            tools=tools, tool_executor=lab.ex, session_messages=[], _append_to_api_cache=lambda messages: None
        )
        costs = []
        for turn in range(100):
            worker.session_messages.append({"role": "user", "content": task, "_turn_id": str(turn)})
            context = []
            events.before_request(worker, context)
            assert events.review.expected == tuple(names) and len(context) == 1
            assert events.review.check(events, "我无法查询，没有相应的工具。") is None
            events.before_request(worker, context)
            events.before_request(worker, context)
            assert len(context) == 2 and "无法确认" in events.review.check(events, "我无法查询，没有相应的工具。")
            costs.append(count_messages_tokens(context))
        assert not lab.calls and max(costs) < 320
        assert "internal_context" not in str(worker.session_messages)
        assert json.dumps([prepared[0], worker.tools], ensure_ascii=False) == prefix
        events.emit("finish")
        print("STEERING", size, len(prefix), count_tools_tokens(tools), max(costs))
