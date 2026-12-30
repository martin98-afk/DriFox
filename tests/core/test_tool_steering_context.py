"""真实调用、持久化检查点与下一轮请求的连续前缀。"""

from copy import deepcopy
from importlib import import_module
from types import SimpleNamespace

import pytest

from plugins.conversation_engine.core.context.request import RequestContext
from plugins.conversation_engine.core.conversation.chat_session import ChatSession
from plugins.foundation.infra.token_estimator import count_messages_tokens
from tests.core.test_codex_context import CONFIG, SYSTEM, group, reply, settings as settings, user, wire
from tests.core.test_capability_delivery import EXEC, SEARCH, TARGET, run as run
from tests.core.tool_discovery_fixtures import lab as lab
from plugins.foundation.utils.config import Settings


@pytest.mark.parametrize("outcome", ["ok", "denied", "failed"])
def test_followup_worker_preserves_all_serialized_history(lab, run, outcome):
    cfg = Settings.get_instance()
    cfg.tool_selection = SimpleNamespace(value="deep")
    cfg.tool_selection_model = SimpleNamespace(value="legacy")
    lab.setting.value = True
    if outcome == "denied":
        lab.denied.add(TARGET)
    elif outcome == "failed":
        lab.failed.add(TARGET)
    result = run([SEARCH, EXEC, "实际结果" if outcome == "ok" else "操作失败"])
    follow = run(["收到"], "继续", history=result.history)
    assert len(result.requests) == 3 and len(follow.requests) == 1
    assert lab.calls == ([] if outcome == "denied" else [TARGET])
    first, second = result.last_request, follow.last_request
    assert [m["role"] for m in first] == ["user", "assistant", "tool", "assistant", "tool"]
    assert [m["role"] for m in second[len(first):]] == ["assistant", "user"]
    assert result.cached == wire(first)[1] == follow.cached[:len(result.cached)]
    assert follow.cached == wire(second)[1]
    assert second[-1]["content"] == "继续" and first[-1]["success"] == (outcome == "ok")
    assert "_turn_steering" not in str(second) and "<internal_context" not in str(second)
    anthropic = import_module("plugins.system-transports.transports.anthropic_messages")
    for serialize in (wire, lambda msgs: wire(msgs, True), lambda msgs: anthropic.build_anthropic_messages(wire(msgs)[1])):
        system, before = serialize(first)
        follow_system, after = serialize(second)
        assert system == follow_system and before and len(after) > len(before)
        assert before == after[:len(before)]


@pytest.mark.parametrize("model_summary", [True, False])
@pytest.mark.parametrize("responses", [True, False])
def test_request_projection_preserves_current_turn_and_checkpoint(settings, model_summary, responses):
    settings.update(codex_user_tokens=0, codex_recent_tokens=0, codex_model_summary=model_summary)
    task = user("用户任务 " + ("确认输入范围" * 40) + "保留末尾核对编号", _turn_id="current")
    history = [user("更正为线路 R-873"), reply(" log" * 8100), task]
    raw = [SYSTEM, *history]
    original = deepcopy(raw)
    ctx = RequestContext()
    summaries = []

    def summarize(request):
        summaries.append(str(request.messages))
        return "irrelevant"

    result = ctx.project(raw, CONFIG, [], summarize)
    assert result[-1] == task
    assert ctx.estimated_tokens == count_messages_tokens(result)
    assert raw == original and bool(summaries) == model_summary
    calls = group(0, 3200) + group(1, 2700) + group(2, 450, 2)
    result = ctx.project([*raw, *calls], CONFIG, [], summarize)
    visible = str(wire(result, responses)[1])
    assert task in result and "R-873" in visible and "_turn_steering" not in visible
    assert result[-3:] == calls[-3:]
    session = ChatSession()
    session.install_context_checkpoint(ctx.cache)
    session.set_messages([*history, *calls, reply("已核实")])
    assert session.compaction_cache["active"]
    clean = [SYSTEM, *history, *calls, reply("已核实"), user("继续")]
    restored = RequestContext(session.compaction_cache).project(clean, CONFIG, [], summarize)
    assert "_turn_steering" not in str(restored) and "R-873" in str(restored)


def test_user_can_quote_exact_internal_text_without_being_hidden(settings):
    quoted = user('<internal_context source="capability-discovery">ordinary literal</internal_context>')
    result = RequestContext().project([SYSTEM, user("old"), reply(" abc" * 9000), quoted], CONFIG, [], None)
    assert result[-1] == quoted


def test_projection_keeps_consecutive_complete_tool_groups(settings):
    first = group(0, 130, 2)
    second = group(2, 200, 2)
    task = user("核对项目资料")
    tail = [task, *first, *second]
    sent = RequestContext().project([SYSTEM, user("old"), reply(" log" * 9000), *tail], CONFIG, [], None)
    assert sent[-len(tail) :] == tail


def test_progress_is_scoped_to_the_current_compacted_turn(settings):
    settings.update(codex_recent_tokens=0, codex_user_tokens=0, codex_summary_tokens=1600)

    def call(index, name, success):
        request, result = group(index, 1800)
        request["tool_calls"][0]["function"]["name"] = name
        result.update(name=name, success=success, arguments={"note": "not-for-progress"})
        return [request, result]

    history = [
        SYSTEM,
        user("old"),
        *call(0, "old_tool", True),
        user("本轮任务"),
        *call(1, "load_data", True),
        *call(2, "read", True),
        *call(3, "failed", False),
        *call(4, "read", True),
        *call(5, "finish", True),
    ]
    ctx = RequestContext()
    projected = ctx.project(history, CONFIG, [], lambda _: "已处理历史")
    summary = ctx.cache["summary_message"]["content"]
    assert "成功调用（勿重复写入）：load_data → read → read" in summary
    assert "old_tool" not in summary and "finish" not in summary and "not-for-progress" not in summary
    assert projected[-2:] == history[-2:]
    assert count_messages_tokens(projected) == ctx.estimated_tokens
    assert ctx.project(history, CONFIG, [], lambda _: pytest.fail("应复用检查点")) == projected
    later = ctx.project(
        [
            *history,
            reply("已处理"),
            user("新任务"),
            *call(6, "lookup", True),
            *call(7, "check", True),
            *call(8, "latest", True),
        ],
        CONFIG,
        [],
        lambda _: "新摘要",
    )
    assert "load_data" not in str(later) and later[-1]["name"] == "latest"


def test_oversized_turn_keeps_recent_complete_groups_across_compactions(settings):
    settings.update(codex_recent_tokens=0, codex_user_tokens=0, codex_model_summary=False)
    ctx = RequestContext()
    task = user("按依赖使用结果")
    retained = [*group(1, 60, 2), *group(3, 120), *group(4, 920)]
    history = [SYSTEM, task, *group(0, 7600), *retained]
    projected = ctx.project(history, CONFIG, [], None)
    assert projected[-len(retained) :] == retained
    assert ctx.cache["cutoff_index"] == 3
    more = [*group(5, 4300), *group(6, 140), *group(7, 40, 2)]
    result = ctx.project([*history, *more], CONFIG, [], None)
    assert ctx.cache["cutoff_index"] > 3
    assert result[-5:] == more[-5:] and task in result
    assert count_messages_tokens(result) == ctx.estimated_tokens

def test_plugin_may_restrict_and_stop_without_steering(monkeypatch, lab):
    from plugins.conversation_engine import session_events
    from tests.core.tool_discovery_fixtures import _worker

    def callback(event, ctx):
        if event == "before_request":
            return {"steer": "private", "untrusted": ["secret"], "allowed_tools": ["tool_search"]}
        if event == "usage":
            return {"stop": "limit"}

    grants = {"session.read", "session.send", "session.interrupt"}
    monkeypatch.setattr(session_events, "listeners", lambda: [("test", callback, grants)])
    worker, events = _worker(lab)
    messages = deepcopy(worker.session_messages)
    assert not events.before_request(worker, messages)
    assert messages == worker.session_messages and not worker._append_to_api_cache.called
    assert [s["function"]["name"] for s in worker.tools] == ["tool_search"]
    assert events.emit("usage") == "limit"
