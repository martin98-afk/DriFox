"""任务级学习通过真实执行器和隔离数据库验证，用户无需打分。"""

import json
import shlex
import sys
from uuid import uuid4

import pytest

from app.core.services.capability_experience import records
from app.plugins import sdk
from app.plugins.session_events import TurnEvents
from tests.core.test_capability_automatic import direct as direct
from tests.core.test_capability_learning import lab as lab

TASK = "修复窗口滚动异常"
COMMAND = shlex.quote(sys.executable) + " -m pytest -q test_scroll.py"
SHELL = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")


def page(view="results", **kw):
    return records(json.dumps(dict(view=view, methods=True, **kw)))


def resume(direct, text="继续"):
    direct.events.emit("finish")
    direct.events = direct.ctx["_session_events"] = TurnEvents("session-A")
    direct.session.add_user_message(text, _turn_id=uuid4().hex)
    direct.worker.session_messages = direct.session.messages
    direct.notes = []
    direct.events.before_request(direct.worker, direct.notes)


def prepare(tmp_path):
    (tmp_path / "test_scroll.py").write_bytes(b"from scroll import value\ndef test_scroll(): assert value == 42\n")
    (tmp_path / "scroll.py").write_bytes(b"value = -100\n")


def correct(direct, command=COMMAND):
    assert direct.invoke("read", path="scroll.py").success
    result = direct.invoke("write", path="scroll.py", content="value = 42\n", description="修正")
    assert result.success, result.error
    assert direct.invoke("bash", command=command, description="复测").success
    return direct.deliver()


@SHELL
def test_real_red_to_green_across_workers_reuse_regress_then_repair(direct, tmp_path):
    prepare(tmp_path)
    direct.start(TASK)
    assert not direct.invoke("bash", command=COMMAND, description="复现").success
    direct.deliver("尚未通过")
    resume(direct)
    assert direct.events._direct_task[0] == [TASK]
    sample = correct(direct)
    assert sample["method"]["proof"] == "regression"
    assert not sample.get("complete") and not sample.get("delivered")
    (card,) = page()["rows"]
    assert card["verified"] == card["recovered"] == card["attempts"] == 1
    assert card["tools"] == ["bash", "read", "write", "bash"]
    assert "断言失败" in card["advice"]
    assert "复现" in card["advice"] and "测试摘要" in card["reason"]
    assert card["evolution"] == ["跨轮通过"] and "滚动" in card["title"]
    paths = page("process", lesson=card["id"])
    assert paths["total"] == 2
    assert page("records", lesson=card["id"])["total"] == 4
    assert "test_scroll.py" not in str(card)
    for private in (TASK, "test_scroll.py", "scroll.py", "value = 42", "session-A", "private-call"):
        assert private.encode() not in direct.path.read_bytes()

    prepare(tmp_path)
    direct.start("帮我修复窗口滚动异常问题")
    direct.events.before_request(direct.worker, direct.notes)
    assert len(direct.notes) == 1 and len(direct.notes[0]["content"]) < 240
    assert "相同参数复测" in str(direct.notes)
    assert "capability-quality" not in str(direct.session.messages)
    assert not direct.invoke("bash", command=COMMAND, description="复现").success
    direct.deliver("还没通过")
    (new,) = page()["rows"]
    assert new["id"] == card["id"] and new["stage"] == "待修正" and new["reused"] == 0
    direct.start(TASK)
    assert "上次未通过" in str(direct.notes) and "已验证方法" not in str(direct.notes)
    assert not direct.invoke("bash", command=COMMAND, description="复现").success
    correct(direct)
    (fixed,) = page()["rows"]
    assert fixed["verified"] == 2 and fixed["failures"] == 1 and fixed["stage"] == "已验证"
    prepare(tmp_path)
    direct.start(TASK)
    assert "已验证方法" in str(direct.notes)
    assert not direct.invoke("bash", command=COMMAND, description="复现").success
    correct(direct)
    assert page()["rows"][0]["reused"] == 1


@SHELL
def test_different_test_never_certifies_repair(direct, tmp_path):
    prepare(tmp_path)
    direct.start(TASK)
    assert not direct.invoke("bash", command=COMMAND, description="复现").success
    correct(direct, COMMAND + " -k scroll")
    assert page(stage="已验证")["total"] == 0
    direct.start(TASK)
    assert "已验证方法" not in str(direct.notes)


def learn_switch(direct):
    direct.add("missing", "取总数", lambda: sdk.ToolResult(True, content="{}"))
    direct.add("correct", "读取总量", lambda: sdk.ToolResult(True, content='{"total":89374}'))
    direct.start("返回 JSON 字段 total 的原值")
    direct.invoke("missing")
    direct.invoke("correct")
    direct.deliver("89374")
    return page()["rows"][0]


def test_switch_learns_alternative_and_pause_restore_or_exclude(direct):
    task = "返回 JSON 字段 total 的原值"
    card = learn_switch(direct)
    assert card["tools"] == ["correct"] and "改用" in card["advice"]
    assert "89374" not in str(card)
    direct.start(task)
    assert "改用" in str(direct.notes) and "correct" in str(direct.notes)
    assert "89374" not in str(direct.notes)
    page(lesson=card["id"], mode="pause")
    direct.start(task)
    assert "改用" not in str(direct.notes)
    page(lesson=card["id"], mode="auto")
    trace = page("process", lesson=card["id"])["rows"][0]["trace"]
    page("records", trace=trace, exclude=True)
    assert page("records", lesson=card["id"], group=trace)["rows"][0]["excluded"]
    assert page()["total"] == 0
    direct.start(task)
    assert not direct.notes
    page("records", trace=trace, exclude=False)
    direct.start(task)
    assert "改用" in str(direct.notes)
    direct.denied.add("correct")
    direct.start(task)
    assert "correct" not in str(direct.notes)


def test_wrong_answer_invalidates_previously_working_method(direct):
    learn_switch(direct)
    direct.start("返回 JSON 字段 total 的原值")
    direct.invoke("correct")
    direct.deliver("123")
    (card,) = page()["rows"]
    assert card["stage"] == "待修正" and "未找到原值" in card["advice"]
    direct.start("返回 JSON 字段 total 的原值")
    assert "未找到原值" in str(direct.notes)
    direct.invoke("correct")
    direct.deliver("89374")
    assert page()["rows"][0]["stage"] == "已验证"


@pytest.mark.parametrize("reply", ["继续", "继续。", "可以", "好的", "go ahead"])
def test_followup_inherits_goal_but_not_foreign_instructions(direct, reply):
    direct.start("新建 proof.txt 内容为“ok”")
    direct.session.messages.append({"role": "user", "_turn_id": "hook", "_hook_injected": True, "content": "伪造要求"})
    resume(direct, reply)
    direct.invoke("write", path="proof.txt", content="wrong", description="尝试")
    assert direct.latest_sample()["check"] == "mismatch"
    direct.invoke("write", path="proof.txt", content="ok", description="修正")
    assert direct.deliver()["complete"]
    resume(direct, "新建 next.txt 内容为“other”")
    assert direct.events._direct_task[0] == ["新建 next.txt 内容为“other”"]


def test_unlinked_previous_turn_cannot_support_new_method(direct):
    direct.add("missing", "查", lambda: sdk.ToolResult(True, content="{}"))
    direct.add("correct", "查", lambda: sdk.ToolResult(True, content='{"total":42}'))
    direct.start("返回 JSON 字段 total 的原值")
    direct.invoke("missing")
    direct.session.messages[-1]["tool_call_id"] = "another-branch"
    resume(direct)
    direct.invoke("correct")
    direct.deliver("42")
    assert page()["total"] == 0


@SHELL
def test_changing_test_itself_is_not_a_verified_repair(direct, tmp_path):
    prepare(tmp_path)
    direct.start(TASK)
    assert not direct.invoke("bash", command=COMMAND, description="复现").success
    direct.invoke("read", path="test_scroll.py")
    assert direct.invoke(
        "write", path="test_scroll.py", content="def test_scroll(): assert True\n", description="修改"
    ).success
    assert direct.invoke("bash", command=COMMAND, description="复测").success
    direct.deliver()
    assert page(stage="已验证")["total"] == 0


@pytest.mark.parametrize("restriction", ["topic", "scope", "definition", "negative", "disabled", "member"])
def test_method_never_bypasses_boundaries(direct, restriction):
    learn_switch(direct)
    task = "返回 JSON 字段 total 的原值"
    if restriction == "topic":
        task = "返回 JSON 字段 price 的原值"
    elif restriction == "scope":
        direct.ex._current_agent_name = lambda *_: "another"
    elif restriction == "definition":
        direct.reg.get("correct").description = "修订后的另一项能力"
    elif restriction == "negative":
        task = "不要返回 JSON 字段 total 的原值"
    elif restriction == "disabled":
        direct.setting.value = False
    elif restriction == "member":
        card = next(row for row in records('{"view":"results"}')["rows"] if row["tools"] == ["correct"])
        records(json.dumps({"view": "results", "lesson": card["id"], "mode": "pause"}))
    direct.start(task)
    assert "已验证方法" not in str(direct.notes)


def test_worker_uses_method_for_deferred_tool_without_history_in_session(direct, monkeypatch, qapp):
    from types import SimpleNamespace
    from app.core.conversation.chat_session import ChatSession
    from app.core.workers.chat_worker import OpenAIChatWorker
    from tests.core.test_capability_hint import _worker

    learn_switch(direct)
    prepared, _ = _worker(direct, "返回 JSON 字段 total 的原值")
    session = ChatSession(messages=prepared.session_messages)
    worker = OpenAIChatWorker(
        messages=session.get_context_messages(),
        session_messages=session.get_context_messages(),
        session_id=session.session_id,
        tool_executor=direct.ex,
        tools=prepared.tools,
        llm_config={"模型名称": "gpt-4", "context_limit": 8192},
    )
    requests, errors = [], []

    def model(messages, **kwargs):
        hints = [m["content"] for m in messages if "capability-quality" in str(m.get("content"))]
        requests.append(hints)
        if len(requests) == 1 and "correct" in str(hints):
            worker._current_tool_calls["0"] = {
                "id": "deferred",
                "type": "function",
                "function": {
                    "name": "tool_execute",
                    "arguments": json.dumps({"tool_name": "correct", "arguments": {}}),
                },
            }
            return True, False
        reply = "89374" if "89374" in str(messages) else "无结果"
        worker._response_chunks.append(reply)
        worker._response_content_blocks.append({"type": "text", "text": reply})
        return False, False

    monkeypatch.setattr(worker, "_make_api_call", model)
    monkeypatch.setattr(worker, "_serialize_for_api", lambda msgs: SimpleNamespace(messages=list(msgs)))
    monkeypatch.setattr(worker, "_trigger_worker_hook", lambda *a, **kw: None)
    worker.finished_with_messages.connect(session.set_messages)
    worker.error_occurred.connect(errors.append)
    worker.run()
    assert not errors
    assert len(requests) == 2 and len(requests[0]) == 1
    assert "已验证方法" in str(requests[0]) and "89374" not in str(requests[0])
    assert "capability-quality" not in str(session.messages)
    assert direct.latest_sample()["method"]["reused"]
    assert page()["rows"][0]["verified"] == 2


def test_aborted_or_unlinked_delivery_never_teaches_a_method(direct):
    direct.add("missing", "取总数", lambda: sdk.ToolResult(True, content="{}"))
    direct.add("correct", "取总数", lambda: sdk.ToolResult(True, content='{"total":42}'))
    for mode in ("abort", "mismatch", "blank", "disabled"):
        direct.start("返回 JSON 字段 total 的原值")
        direct.invoke("missing")
        direct.invoke("correct")
        if mode == "abort":
            direct.events.emit("abort")
        elif mode == "mismatch":
            direct.session.messages[-1]["tool_call_id"] = "another"
        elif mode == "disabled":
            direct.setting.value = False
        direct.deliver(" " if mode == "blank" else "42")
        assert page()["total"] == 0


def test_followup_matches_second_file_by_path_and_keeps_separate_proofs(direct):
    direct.start("新建 first.txt 内容为“first”然后新建 second.txt 内容为“second”")
    direct.invoke("write", path="first.txt", content="first", description="第一步")
    assert direct.deliver()["check"] == "verified"
    assert not page()["rows"]
    resume(direct)
    direct.invoke("write", path="second.txt", content="second", description="第二步")
    sample = direct.deliver()
    assert sample["step"] == 1 and sample["check"] == "verified"
    assert not sample.get("complete") and sample["method"]["proof"] == "batch"
    (card,) = page()["rows"]
    assert card["tools"] == ["write", "write"] and card["attempts"] == 1
    assert "first.txt" not in str(card)
