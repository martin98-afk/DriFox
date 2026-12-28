"""检验真实用户任务、临时提示、持久化检查点的边界。"""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from plugins.conversation_engine.core.context.request import RequestContext
from plugins.conversation_engine.core.conversation.chat_session import ChatSession
from plugins.foundation.infra.token_estimator import count_messages_tokens
from plugins.conversation_engine.session_events import TurnEvents, context_messages
from tests.core.test_codex_context import CONFIG, SYSTEM, group, reply, settings as settings, user, wire


def _steer(source, body):
    events = TurnEvents("bench")
    events.steering.extend(context_messages(source, body))
    notes = []
    events.before_request(SimpleNamespace(tools=[], _append_to_api_cache=lambda messages: None), notes)
    return notes


@pytest.mark.parametrize("model_summary", [True, False])
@pytest.mark.parametrize("responses", [True, False])
def test_request_notes_are_never_new_tasks_or_persisted_history(settings, model_summary, responses):
    settings.update(codex_user_tokens=0, codex_recent_tokens=0, codex_model_summary=model_summary)
    task = user("用户任务 " + ("确认输入范围" * 40) + "保留末尾核对编号", _turn_id="current")
    history = [user("更正为线路 R-873"), reply(" log" * 8100), task]
    notes = _steer("capability-discovery", "search-route-only")
    raw = [SYSTEM, *history, *notes]
    original = deepcopy(raw)
    ctx = RequestContext()
    summaries = []

    def summarize(request):
        summaries.append(str(request.messages))
        return "irrelevant"

    result = ctx.project(raw, CONFIG, [], summarize)
    assert task in result and result[-1] == notes[0]
    assert "search-route-only" not in str(ctx.cache) + str(summaries)
    assert ctx.estimated_tokens == count_messages_tokens(result)
    assert raw == original and bool(summaries) == model_summary
    calls = group(0, 3200) + group(1, 2700) + group(2, 450, 2)
    more = _steer("capability-delivery", "verify-route-only")
    result = ctx.project([*raw, *calls, *more], CONFIG, [], summarize)
    visible = str(wire(result, responses)[1])
    assert task in result and "R-873" in visible and visible.count("verify-route-only") == 1
    assert "route-only" not in str(ctx.cache) + str(summaries)
    assert result[-4:] == [*calls[-3:], *more]
    session = ChatSession()
    session.install_context_checkpoint(ctx.cache)
    session.set_messages([*history, *calls, reply("已核实")])
    assert session.compaction_cache["active"]
    clean = [SYSTEM, *history, *calls, reply("已核实"), user("继续")]
    restored = RequestContext(session.compaction_cache).project(clean, CONFIG, [], summarize)
    assert "route-only" not in str(restored) and "R-873" in str(restored)


def test_user_can_quote_exact_internal_text_without_being_hidden(settings):
    quoted = user('<internal_context source="capability-discovery">ordinary literal</internal_context>')
    result = RequestContext().project([SYSTEM, user("old"), reply(" abc" * 9000), quoted], CONFIG, [], None)
    assert result[-1] == quoted


def test_transient_steering_cannot_hide_or_exceed_the_input_limit(settings):
    settings.update(codex_user_tokens=0, codex_recent_tokens=0)
    notes = _steer("capability-delivery", " tool" * 4300)
    raw = [SYSTEM, user(" input" * 4200), *notes]
    with pytest.raises(RuntimeError, match="上下文"):
        RequestContext().project(raw, CONFIG, [], lambda _: pytest.fail("必须在摘要前拒绝"))


def test_projection_keeps_the_correction_between_complete_tool_groups(settings):
    first = group(0, 130, 2)
    second = group(2, 200, 2)
    task = user("核对项目资料")
    hint = _steer("capability-discovery", "工具候选")
    note = _steer("capability-delivery", "仅补后一步")
    tail = [task, *hint, *first, *note, *second]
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


def test_steering_anchor_identity_precedes_call_id_and_keeps_note_order():
    from plugins.conversation_engine.core.context.request import _restore_steering, _split_steering

    def note(i):
        return {"role": "user", "_turn_steering": True, "content": str(i)}

    first, second, lost, blocked, end1, end2 = map(note, range(6))
    anchor = {"role": "assistant", "tool_calls": [{"id": "same"}]}
    replaced = {"role": "assistant", "tool_calls": [{"id": "changed"}]}
    removed = {"role": "user", "content": "已摘要"}
    tool = {"role": "tool", "content": "返回值", "_turn_steering": True}
    raw = [first, anchor, second, replaced, lost, removed, blocked, tool, end1, end2]
    history, notes = _split_steering(raw)
    assert history == [anchor, replaced, removed, tool]
    assert _split_steering(history)[0] is history
    assert [index for index, _ in notes] == [0, 1, 2, 3, 4, 4]
    clone, updated = deepcopy(anchor), deepcopy(replaced)
    projected = [anchor, anchor, clone, updated, tool]
    restored = _restore_steering(projected, history, notes)
    expected = [anchor, first, anchor, clone, second, updated, tool, end1, end2]
    assert all(a is b for a, b in zip(restored, expected, strict=True))
    assert _restore_steering(projected, history, notes[-2:]) == [*projected, end1, end2]
    assert len(projected) == 5


@pytest.mark.parametrize("protocol", ["chat", "responses", "anthropic"])
def test_scoped_host_feedback_is_wire_stable_across_followups(settings, protocol, monkeypatch):
    from importlib import import_module

    import orjson

    from plugins.conversation_engine.core.workers import prompt_feedback as feedback
    from plugins.conversation_engine.session_events import fixed_feedback

    monkeypatch.setattr(feedback, "_recent", feedback.OrderedDict())
    worker = SimpleNamespace(session_id="local", llm_config=CONFIG, tools=[])
    task = user("检查", _turn_id="one")
    old = [SYSTEM, task, *group(0, 20, 2)]
    hint = dict(fixed_feedback("capability-quality", "核对结果")[0], _turn_steering=True)
    after = [*group(2, 25), reply("完成")]
    original = [*old, hint, *after]
    feedback.remember_feedback(worker, original)
    session = ChatSession()
    session.set_messages(orjson.loads(orjson.dumps([*old[1:], *after])))
    session.add_user_message("再检查一次", _turn_id="two")
    history = [SYSTEM, *session.get_context_messages()]
    restored = feedback.restore_feedback(worker, history)

    def send(items):
        ctx = RequestContext()
        projected = ctx.project(items, CONFIG, [], None)
        assert "核对结果" not in str(ctx.cache)
        data = wire(projected, protocol == "responses")[1]
        if protocol == "anthropic":
            adapter = import_module("plugins.system-transports.transports.anthropic_messages")
            data = adapter.build_anthropic_messages(data)[1]
        return data

    before = send(original[:-1])
    assert orjson.dumps(send(restored)[: len(before)]) == orjson.dumps(before)
    assert send(history)[: len(before)] != before
    assert feedback.restore_feedback(worker, restored) is restored
    assert "核对结果" not in str(history) and "核对结果" not in str(session.messages)
    assert "检查" not in str(feedback._recent)
    assert feedback.restore_feedback(worker, history[:-1]) == history[:-1]
    for opts in ({"session_id": "other"}, {"tools": [{"name": "new"}]}, {"llm_config": {"model": "other"}}):
        changed = SimpleNamespace(**{**vars(worker), **opts})
        assert feedback.restore_feedback(changed, history) is history
    edited = deepcopy(history)
    edited[1]["content"] = "更正"
    assert feedback.restore_feedback(worker, edited) is edited
    from plugins.conversation_engine.core.context.request import _restore_steering, _split_steering

    stable, notes = _split_steering(restored)
    clipped = stable[len(old) :]
    assert _restore_steering(clipped, stable, notes) == clipped


def test_plugin_authority_and_untrusted_text_never_enter_feedback_cache(monkeypatch):
    from plugins.conversation_engine.core.workers import prompt_feedback as feedback

    monkeypatch.setattr(feedback, "_recent", feedback.OrderedDict())
    worker = SimpleNamespace(session_id="local", llm_config=CONFIG, tools=[])
    before = [SYSTEM, user("task"), *group(0, 10)]
    for source in ("capability-quality", "capability-discovery", "tool-feedback", "loop-policy", "plugin"):
        notes = [dict(m, _turn_steering=True) for m in context_messages(source, "private", ["untrusted"])]
        feedback.remember_feedback(worker, [*before, *notes, reply("done")])
    assert not feedback._recent
