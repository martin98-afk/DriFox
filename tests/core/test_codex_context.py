"""Codex 请求投影、恢复与 Chat / Responses 前缀契约。"""

from copy import deepcopy
from importlib import import_module

import orjson
import pytest

from app.core.context.pipeline import ContextPipeline
from app.core.context.request import RequestContext
from app.core.infra.token_estimator import count_messages_tokens
from app.plugins.contracts.message_serializer import SerializeContext
from app.plugins.contracts.model_adapter import ProtocolFlags
from app.plugins.managers.plugin_config_store import PluginConfigStore
from app.plugins.registries.context_policy_registry import ContextPolicyRegistry

CONFIG = {"context_limit": 8192, "模型名称": "gpt-4"}
SYSTEM = {"role": "system", "content": "rules"}


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    values = {}
    monkeypatch.setattr(PluginConfigStore, "get", lambda self, plugin, key, *a, **kw: values.get(key))
    registry = ContextPolicyRegistry()
    for name in ["budget_resolvers.codex", "context_tiers.codex_compact", "context_tiers.codex_normalize",
                 "context_tiers.codex_tool_output"]:
        import_module(f"plugins.codex-context.{name}").register(registry)
    assert registry.set_active_resolver("codex")
    monkeypatch.setattr(ContextPolicyRegistry, "get_instance", staticmethod(lambda: registry))
    return values


def user(text, **extra):
    return {"role": "user", "content": text, **extra}


def reply(text):
    return {"role": "assistant", "content": text}


def group(start, size, parallel=1):
    ids = [f"call_{i}" for i in range(start, start + parallel)]
    calls = [{"id": key, "type": "function", "function": {"name": "log", "arguments": "{}"}} for key in ids]
    results = [{"role": "tool", "tool_call_id": key, "name": "log", "content": "start" + " foo" * size + " end",
                "_context_ingested": True} for key in ids]
    return [dict(reply(""), tool_calls=calls), *results]


def wire(messages, responses=False):
    serializer = import_module("plugins.system-serializers.serializers.openai").OpenAIChatSerializer()
    result = serializer.serialize(messages, SerializeContext(flags=ProtocolFlags(use_responses_api=responses)))
    return result.instructions, result.input_items if responses else result.messages


@pytest.mark.parametrize("window,parallel,size", [(8192,1,9000), (32768,3,10500)])
def test_parallel_overflow_preserves_task_and_pairs(window, parallel, size):
    config = {"context_limit":window, "最大输出":1024}
    history = [user("current"), *group(0,size,parallel)]
    before = deepcopy(history)
    view = ContextPipeline().project_for_send(history,config,system_content="rules",tools_tokens=600)
    assert history == before
    assert count_messages_tokens(wire(view.messages)[1]) <= view.budget
    assert view.messages[:2] == history[:2]
    assert [m["tool_call_id"] for m in view.messages[2:]] == [m["tool_call_id"] for m in history[2:]]
    for item in view.messages[2:]:
        assert item["content"].startswith("start") and item["content"].endswith("end")
    preview = ContextPipeline().project_for_ui(history,config,system_content="rules",tools_tokens=600)
    assert preview.messages == view.messages and not preview.summary_request


def test_impossible_input_stops_before_summary_or_send():
    messages=[SYSTEM, user("old"),reply("done"),user("current",params={"f":["file"," bar"*9000]})]
    with pytest.raises(RuntimeError, match="上下文"):
        RequestContext().project(messages,CONFIG,[],lambda _:pytest.fail("超限不应调用摘要"))


def test_attachment_counted_and_included_in_history():
    history=[user("read",params={"file":["x","IMPORTANT"+" foo"*7600]}),reply("done"),user("next")]
    view=ContextPipeline().project_for_send(history,CONFIG)
    assert view.summary_request
    assert "IMPORTANT" in str(view.summary_request.messages)
    assert count_messages_tokens(wire(view.messages)[1])<=view.budget


@pytest.mark.parametrize("responses",[False,True])
def test_append_reload_edit_and_tool_loop_preserve_wire_prefix(responses):
    requests=[]
    def summarize(req):
        requests.append(req)
        return "keep tests running"

    raw=[SYSTEM,user("old"),reply(" foo"*8000),user("review"),reply("recent work"),user("continue")]
    ctx=RequestContext()
    projected=ctx.project(raw,CONFIG,[],summarize)
    assert reply("recent work") in projected
    calls=len(requests)
    assert calls >= 1
    ctx=RequestContext(orjson.loads(orjson.dumps(ctx.cache)))
    for i in range(10):
        first,items=wire(projected,responses)
        raw=[*raw,*group(i,40)]
        projected=ctx.project(raw,CONFIG,[],summarize)
        second,new=wire(projected,responses)
        assert first==second and orjson.dumps(new[:len(items)])==orjson.dumps(items)
    assert len(requests)==calls
    raw[1]=user("edit")
    ctx.project(raw,CONFIG,[],summarize)
    assert len(requests)>calls


def test_latest_task_follows_history_even_after_multiple_compactions():
    raw=[SYSTEM,user("old"), reply(" foo"*7600),user("new")]
    ctx=RequestContext()
    for i in range(12):
        result=ctx.project(raw,CONFIG,[],lambda req:"summary")
        assert result.index(user("old"))<result.index(user("new"))
        assert next(j for j,m in enumerate(result) if m.get("_compaction_summary")) < result.index(user("new"))
        assert count_messages_tokens(result)<=7782
        raw.extend(group(i,2900))


def test_small_summary_and_changed_settings(settings):
    raw=[user("old"),reply(" foo"*7600),user("new")]
    ctx=RequestContext()
    ctx.project(raw,CONFIG,[],lambda req:"initial summary")
    settings.update(codex_user_tokens=0,codex_summary_tokens=64)
    projected=ctx.project(raw,CONFIG,[],lambda req:"short")
    assert user("old") not in projected
    assert "short" in str(projected) and "initial summary" not in str(projected)


def test_summary_covers_middle_and_respects_output_reserve():
    raw=[user("old"),reply(" foo"*3800+"MIDDLE_FACT"+" bar"*3800),user("new")]
    requests=[]
    RequestContext().project(raw,CONFIG,[],lambda req: requests.append(req) or "summary")
    assert "MIDDLE_FACT" in str([r.messages for r in requests])
    assert all(count_messages_tokens(r.messages)+r.max_tokens<=8192 for r in requests)


@pytest.mark.parametrize("responses", [False, True])
def test_clipped_parallel_results_stay_frozen_after_reload_and_append(responses):
    raw = [SYSTEM, user("current"), *group(0, 6000, 2)]
    ctx = RequestContext()
    first = ctx.project(raw, CONFIG, [], lambda req: pytest.fail("无旧历史"))
    assert count_messages_tokens(first) < 7000
    assert b"foo" not in orjson.dumps(ctx.cache)
    ctx = RequestContext(orjson.loads(orjson.dumps(ctx.cache)))
    for i in range(10):
        raw.extend(group(i + 2, 20))
        result = ctx.project(raw, CONFIG, [], lambda req: pytest.fail("无需重复摘要"))
        assert orjson.dumps(wire(first, responses)) == orjson.dumps(wire(result[:len(first)], responses))
    raw[3] = {**raw[3], "content": "edited"}
    replay = ctx.project(raw, CONFIG, [], lambda req: "summary")
    assert any(m["content"]=="edited" for m in replay)


@pytest.mark.parametrize("responses", [False, True])
def test_hundred_rounds_preserve_wire_prefix_between_compactions(responses, settings):
    settings["codex_model_summary"] = False
    ctx=RequestContext()
    raw=[SYSTEM,user("current")]
    prior=[]
    reused=0
    saved=None
    for i in range(100):
        raw.extend(group(i, 300))
        result=ctx.project(raw, CONFIG, [], lambda req: pytest.fail("已禁用模型摘要"))
        assert count_messages_tokens(result) <= 7782
        assert user("current") in result
        _, items=wire(result,responses)
        if saved == ctx.cache and prior:
            assert orjson.dumps(items[:len(prior)]) == orjson.dumps(prior)
            reused+=1
        saved=ctx.cache
        prior=items
    assert 90<=reused<99


@pytest.mark.parametrize("message", [
    "prompt is too long: 9029 tokens > 8192 maximum",
    "This model's maximum context length is 8,192 tokens. However, your messages resulted in 9029 tokens.",
])
def test_worker_retries_from_original_and_keeps_task(monkeypatch,message):
    import queue
    from types import SimpleNamespace
    from typing import Any

    from tests.core.test_bad_request_error_classification import _make_bad_request
    from tests.core.test_retry_interject_abort import _make_worker, _SignalStub

    worker: Any = _make_worker(None, queue.Queue(),monkeypatch)
    worker.llm_config={**CONFIG,"context_limit":32768}
    worker.context_checkpoint=_SignalStub()
    worker._emit_compaction_status=lambda state:None
    worker._serialize_for_api=lambda msgs:SimpleNamespace(messages=wire(msgs)[1])
    sent=[]
    def stream(config,messages,**kw):
        sent.append(deepcopy(kw["api_messages"]))
        if len(sent)==1:
            raise _make_bad_request(message)
        return iter([])
    worker._chat_transport.create_stream=stream
    raw=[SYSTEM,user("do it"),*group(1,4500,2)]
    before=deepcopy(raw)
    assert worker._make_api_call(raw)==(True,True)
    assert raw==before and len(sent)==2
    assert sent[1][:3]==sent[0][:3] and len(sent[1])==5
    assert count_messages_tokens(sent[1])<=7782
    assert worker._api_messages_cache==sent[0]
    assert worker._request_context.provider_limit==8192


def test_model_failure_does_not_commit_partial_segments():
    raw=[SYSTEM,user("old"),reply(" foo"*9000),user("current")]
    ctx=RequestContext()
    answers=iter(["INCOMPLETE",""])
    result=ctx.project(raw,CONFIG,[],lambda req:next(answers))
    assert "INCOMPLETE" not in str(result) and "历史摘录" in str(result)
    assert result==ctx.project(raw,CONFIG,[],lambda req:pytest.fail("应复用摘录"))


def test_tool_definitions_alone_exhaust_window():
    tools=[{"type":"function","function":{"name":"log","description":" foo"*10000}}]
    with pytest.raises(RuntimeError,match="工具"):
        RequestContext().project([SYSTEM,user("current")],CONFIG,tools,lambda _:pytest.fail("预算不足"))


@pytest.mark.parametrize("responses", [False,True])
def test_params_once_and_in_order(responses):
    messages=[user("current", params={"b":["file", "SECOND"],"a": ["file","FIRST"]})]
    _,payload=wire(messages, responses)
    text=payload[0]["content"]
    if responses:
        text=text[0]["text"]
    assert text=="SECOND\n\nFIRST\n\ncurrent"
    assert count_messages_tokens(messages)==count_messages_tokens([user(text)])


@pytest.mark.parametrize("with_history", [False,True])
def test_session_reload_with_clips_and_branch(with_history):
    from app.core.conversation.chat_session import ChatSession

    history=[user("old"), reply(" foo"*8000)] if with_history else []
    session=ChatSession(messages=[*history,user("task"),*group(0, 9400)])
    ctx=RequestContext()
    projected=ctx.project(session.messages,CONFIG,[],lambda req:"past",session.install_context_checkpoint)
    assert session.compaction_cache["clips"]
    session.set_messages([*session.messages,*group(1,40)])
    loaded=ChatSession.from_dict(orjson.loads(orjson.dumps(session.to_dict())))
    assert loaded.compaction_cache["clips"]
    replay=RequestContext(loaded.compaction_cache).project(loaded.messages,CONFIG,[],lambda req:pytest.fail("复用"))
    assert wire(replay[:len(projected)])==wire(projected)
    loaded.set_messages([user("branch")])
    assert not loaded.compaction_cache["active"]


def test_shrinking_window_resizes_existing_checkpoint_without_losing_task():
    ctx=RequestContext()
    raw=[user(" foo"*13000),reply(" bar"*21000),user("CURRENT")]
    first=ctx.project(raw,{**CONFIG,"context_limit":32768},[],lambda req:"summary")
    assert count_messages_tokens(first)>8192
    second=ctx.project(raw,CONFIG,[],lambda req:pytest.fail("不重复摘要"))
    assert second[-1]==user("CURRENT")
    assert count_messages_tokens(second)<=7782 and "summary" in str(second)
    assert ctx.project(raw,CONFIG,[],lambda req:pytest.fail("不重复摘要"))==second


def test_stale_summary_not_reused_after_user_param_edit():
    ctx=RequestContext()
    raw=[user("review",params={"file":["x","before"]}),reply(" foo"*8000),user("current")]
    ctx.project(raw,CONFIG,[],lambda req:"stale")
    raw[0]["params"]["file"][1]="after"
    projected=ctx.project(raw,CONFIG,[],lambda req:"fresh")
    assert "stale" not in str(projected) and "fresh" in str(projected)


def test_tool_abort_and_duplicate_are_normalized_without_changing_history():
    raw=[user("current"),*group(0,50,2)]
    raw[-1]=dict(raw[-2])
    before=deepcopy(raw)
    result=RequestContext().project(raw,CONFIG,[],lambda _:pytest.fail())
    assert result[-1]["content"]=="aborted" and result[-1]["tool_call_id"]=="call_1"
    assert raw==before


@pytest.mark.parametrize("responses", [False,True])
def test_new_large_group_alone_never_rewrites_short_cached_prefix(responses):
    raw=[SYSTEM,user("old"),reply("short"),user("task"),*group(0,1100)]
    ctx=RequestContext()
    def no_summary(req):
        pytest.fail("之前的历史很短，只应缩减新组")
    first=ctx.project(raw,CONFIG,[],no_summary)
    raw.extend(group(1,6100,2))
    next_request=ctx.project(raw,CONFIG,[],no_summary)
    assert wire(first,responses)==wire(next_request[:len(first)],responses)
    assert count_messages_tokens(next_request)<=7782
    assert len(next_request)==len(raw)
    assert "clips" in ctx.cache and not ctx.cache.get("summary_message")


def test_builtin_retry_never_sends_system_only():
    from app.core.workers.chat_worker import OpenAIChatWorker
    worker=OpenAIChatWorker.__new__(OpenAIChatWorker)
    worker.llm_config=CONFIG
    worker.tools=None
    raw=[SYSTEM,user("task"),*group(0,9000)]
    before=deepcopy(raw)
    assert OpenAIChatWorker._trim_messages_for_context(worker,raw,"9029 tokens > 8192") is None
    assert raw==before
