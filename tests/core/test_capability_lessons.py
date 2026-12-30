"""跨轮经验、人工选择与宿主三层视图共用真实的本地记录。"""

import json

import pytest

from plugins.tool_runtime.runtime.capability_experience import records
from drifox_zero import sdk
from tests.core.test_capability_automatic import direct as direct
from tests.core.test_capability_learning import lab as lab


def page(view="results", **request):
    return records(json.dumps({"view": view, **request}))


def change(card, mode):
    result = page(lesson=card["id"], mode=mode)
    assert "error" not in result
    assert next(item for item in result["rows"] if item["id"] == card["id"])["mode"] == mode


def test_same_ssh_skill_grouped_without_implying_login(direct):
    direct.add("ssh_list_connections", "列出已保存的 SSH 连接")
    for _ in range(3):
        direct.start("列出已保存的 SSH 连接")
        direct.invoke("ssh_list_connections")
        direct.deliver()
    (card,) = page()["rows"]
    assert card["title"] == "查看已保存的 SSH 连接" and card["stage"] == "待验证"
    assert card["verified"] == 0 and card["success"] == card["calls"] == 3
    assert "无法证明" in card["advice"]
    assert "private-" not in str(card) and "features" not in str(card)
    paths = page("process", lesson=card["id"])
    assert paths["total"] == 3 and len(paths["rows"][0]["steps"]) == 1
    trace = paths["rows"][0]["trace"]
    assert page("records", group=trace)["total"] == 1
    page("records", trace=trace, exclude=True)
    assert page()["rows"][0]["calls"] == 2
    assert page("process")["total"] == 2
    assert page("records")["total"] == 3
    page("records", trace=trace, exclude=False)
    assert page()["rows"][0]["calls"] == 3


def test_prefer_pause_and_automatic_change_real_discovery_and_direct_advice(direct):
    for name in ("alpha", "beta"):
        direct.add(name, "查询发票")
        direct.start("查询发票")
        direct.invoke(name)
        direct.deliver()
    direct.turn()
    name = "beta" if "[工具] alpha " in direct.search("查询发票", top_k=1) else "alpha"
    card = next(item for item in page()["rows"] if item["tools"] == [name])
    change(card, "prefer")
    direct.turn()
    result = direct.search("查询发票", top_k=1)
    assert "[工具] " + name + " " in result and "人工优先" in result
    direct.start("查询发票")
    assert name in str(direct.notes) and len(direct.notes) == 1
    direct.invoke(name)
    assert direct.deliver()["reuse"]
    assert page()["rows"][0]["reused"] == 1
    change(card, "pause")
    direct.start("查询发票")
    assert not direct.notes
    assert "[工具] " + name + " " not in direct.search("查询发票", top_k=1)
    assert direct.invoke(name).success
    assert not direct.deliver()["reuse"]
    change(card, "auto")
    direct.start("查询发票")
    assert not direct.notes
    assert "人工优先" not in direct.search("查询发票")


def test_lesson_verified_reused_failed_then_fixed_without_manual_rating(direct):
    task = "返回 JSON 字段 total 的原值"
    direct.add("totals", "取总数", lambda: sdk.ToolResult(True, content='{"total":42}'))
    for _ in range(2):
        direct.start(task)
        assert not direct.notes
        direct.invoke("totals")
        direct.deliver("42")
    direct.start(task)
    assert "多次通过验收" in str(direct.notes) and "totals" in str(direct.notes)
    direct.invoke("totals")
    direct.deliver("142")
    (card,) = page()["rows"]
    assert card["stage"] == "待修正" and card["verified"] == 2 and card["reused"] == 1
    change(card, "prefer")
    direct.start(task)
    assert "未找到原值" in str(direct.notes) and "人工优先" not in str(direct.notes)
    direct.invoke("totals")
    direct.deliver("42")
    assert page()["rows"][0]["stage"] == "已验证"
    direct.start(task)
    assert "人工优先" in str(direct.notes) and "未找到原值" not in str(direct.notes)
    change(card, "pause")
    direct.start(task)
    assert not direct.notes


def test_process_links_failed_choice_to_corrected_tool_and_limits_output(direct):
    direct.add("miss", "查询总数", lambda: sdk.ToolResult(True, content="{}"))
    direct.add("ok", "查询总数", lambda: sdk.ToolResult(True, content='{"total":69874}'))
    direct.start("返回 JSON 字段 total 的原值")
    direct.invoke("miss")
    direct.invoke("ok")
    direct.deliver("69874")
    steps = page("process")["rows"][0]["steps"]
    assert [s["action"] for s in steps] == ["调用", "换用"]
    assert steps[0]["failed"] and not steps[1]["failed"] and steps[1]["delivered"]
    assert "69874" not in str(steps) and "69874" not in str(page())
    assert {item["stage"] for item in page()["rows"]} == {"待修正", "已验证"}


def test_pausing_combination_removes_star_and_direct_reuse_only_in_same_scope(direct):
    parts = ["新建 demo.txt 内容为“hello”", "读取 demo.txt"]
    direct.start("然后".join(parts))
    direct.invoke("write", path="demo.txt", content="hello", description="创建")
    direct.invoke("read", path="demo.txt")
    direct.deliver()
    (card,) = page()["rows"]
    assert card["tools"] == ["write", "read"]
    assert "demo.txt" not in str(card) and "hello" not in str(card)
    direct.turn()
    assert "★" in direct.search(*parts)
    change(card, "pause")
    assert "★" not in direct.search(*parts)
    change(card, "prefer")
    assert "★" in direct.search(*parts)
    direct.ex._current_agent_name = lambda ctx, sid: (ctx or {}).get("agent_name", "assistant")
    direct.turn(agent="other")
    assert "★" not in direct.search(*parts)
    direct.start("然后".join(parts))
    assert "write → read" in str(direct.notes)
    direct.denied.add("read")
    direct.start("然后".join(parts))
    assert not direct.notes


@pytest.mark.parametrize("mode", ["fake", "delete", True, None])
def test_invalid_mode_cannot_change_existing_lesson(direct, mode):
    direct.add("one", "查询发票")
    direct.start("查询发票")
    direct.invoke("one")
    (card,) = page()["rows"]
    assert page(lesson=card["id"], mode=mode).get("error")
    assert page(lesson="deadbeef", mode="pause").get("error")
    assert page()["rows"][0]["mode"] == "auto"


def test_worker_uses_learned_deferred_plugin_and_verifies_new_value(direct, monkeypatch, qapp):
    from types import SimpleNamespace
    from plugins.conversation_engine.core.conversation.chat_session import ChatSession
    from tests.core.test_capability_hint import _worker

    task = "返回 JSON 字段 total 的原值"
    calls = []

    def lookup():
        calls.append(1)
        return sdk.ToolResult(True, content=json.dumps({"total": 8990 + len(calls)}))

    direct.add("totals", "读取业务统计", lookup)
    for value in ("8991", "8992"):
        direct.start(task)
        direct.invoke("totals")
        direct.deliver(value)
    prepared, _ = _worker(direct, task)
    assert "totals" not in [s["function"]["name"] for s in prepared.tools]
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
        hints = [m["content"] for m in messages if "capability-quality" in str(m.get("content"))]
        requests.append(hints)
        if len(requests) == 1 and "totals" in str(hints):
            worker._current_tool_calls["0"] = {
                "id": "reuse-call",
                "type": "function",
                "function": {"name": "tool_execute", "arguments": json.dumps({"tool_name": "totals", "arguments": {}})},
            }
            return True, False
        text = "8993" if "8993" in str(messages) else "缺少结果"
        worker._response_chunks.append(text)
        worker._response_content_blocks.append({"type": "text", "text": text})
        return False, False

    monkeypatch.setattr(worker, "_make_api_call", model)
    monkeypatch.setattr(worker, "_serialize_for_api", lambda msgs: SimpleNamespace(messages=list(msgs)))
    monkeypatch.setattr(worker, "_trigger_worker_hook", lambda *a, **kw: None)
    worker._owner.finished_with_messages.connect(session.set_messages, mode="direct")
    worker._owner.error_occurred.connect(errors.append, mode="direct")
    drive(worker)
    assert not errors
    assert len(requests) == 2 and len(requests[0]) == 1 and "tool_execute" in str(requests[0])
    assert len(str(requests[0])) < 220 and "8991" not in str(requests[0]) and "8992" not in str(requests[0])
    assert len(calls) == 3 and "capability-quality" not in str(session.messages)
    sample = direct.latest_sample()
    assert sample["reuse"] and sample["origin"] == "discovery" and sample["complete"] and sample["delivered"]
    (card,) = page()["rows"]
    assert card["verified"] == 3 and card["reused"] == 1


def test_preference_does_not_override_denial_or_other_task(direct):
    from tests.core.test_capability_hint import _worker

    direct.add("alpha", "处理工单和发票")
    direct.start("查询发票")
    direct.invoke("alpha")
    change(page()["rows"][0], "prefer")
    direct.start("查询工单")
    assert not direct.notes
    direct.start("不要查询发票")
    assert not direct.notes
    for restriction in ("denied", "dangerous", "team_only", "changed"):
        entry = direct.reg.get("alpha")
        direct.denied.clear()
        entry.danger = "safe"
        entry.team_only = False
        if restriction == "denied":
            direct.denied.add("alpha")
        elif restriction == "dangerous":
            entry.danger = "dangerous"
        elif restriction == "team_only":
            entry.team_only = True
        else:
            entry.description = "换成别的用途"
        worker, events = _worker(direct, "查询发票")
        notes = []
        events.before_request(worker, notes)
        assert "人工优先" not in str(notes)


def test_auxiliary_failure_does_not_change_read_lesson_or_history(direct, tmp_path):
    from plugins.tool_runtime.runtime import capability_learning as learning

    (tmp_path / "input.txt").write_bytes(b"setup")
    direct.start("读取 input.txt")
    direct.invoke("read", path="input.txt")
    direct.deliver()
    (original,) = page()["rows"]
    direct.start("新建 a.txt 内容为“ok”")
    direct.invoke("read", path="missing.txt")
    assert direct.latest_sample()["auxiliary"]
    direct.invoke("write", path="a.txt", content="ok", description="创建")
    direct.deliver()
    pending = page(stage="待验证")
    assert pending["counts"] == {"已验证": 1, "待验证": 1, "待修正": 0}
    assert pending["rows"] == [original]
    (verified,) = page(stage="已验证")["rows"]
    assert verified["tools"] == ["write"] and verified["verified"] == 1
    assert page("process", lesson=original["id"])["total"] == 1
    (path,) = page("process", lesson=verified["id"])["rows"]
    assert [step["name"] for step in path["steps"]] == ["write"]
    rows = page("records", group=path["trace"], lesson=verified["id"])["rows"]
    assert [row["auxiliary"] for row in rows] == [False, True]
    assert len(learning._history(direct.events._direct_run.scope)) == 2


@pytest.mark.parametrize("reply", ["继续", "可以", "好的", "continue"])
def test_bare_followup_never_becomes_a_lesson_even_for_legacy_rows(direct, reply):
    from plugins.tool_runtime.runtime import capability_learning as learning

    direct.add("lookup", "查询发票")
    direct.start(reply)
    direct.invoke("lookup")
    sample = direct.deliver()
    assert sample["auxiliary"] and not sample.get("delivered")
    scope = direct.events._direct_run.scope
    # 旧版把简短确认语的特征与一次调用失败绑定。
    legacy = dict(sample, features=learning._vector(reply, scope), auxiliary=False, ok=False, check="error")
    learning._store(scope, legacy)
    before = direct.path.read_bytes()
    assert page()["total"] == page("process")["total"] == 0
    assert learning._history(scope) == []
    assert page("records")["total"] == 2
    assert direct.path.read_bytes() == before
    direct.start("继续查询发票")
    direct.invoke("lookup")
    assert not direct.deliver()["auxiliary"]
    assert page()["total"] == 1


def test_late_verification_survives_many_setup_reads_and_trailing_admin(direct, tmp_path):
    (tmp_path / "input.txt").write_bytes(b"setup")
    direct.add("todowrite", "更新待办")
    direct.start("新建 a.txt 内容为“ok”")
    for _ in range(24):
        direct.invoke("read", path="input.txt")
    assert page("records")["total"] == 16
    direct.invoke("write", path="a.txt", content="ok", description="创建")
    direct.invoke("todowrite")
    direct.deliver()
    assert page("records")["total"] == 17
    (card,) = page(stage="已验证")["rows"]
    assert card["tools"] == ["write"] and card["calls"] == 1
    assert page("process")["total"] == 1


def test_auxiliary_after_verified_attempt_does_not_take_delivery(direct):
    direct.add("todowrite", "更新待办")
    direct.start("新建 a.txt 内容为“ok”")
    direct.invoke("write", path="a.txt", content="ok", description="创建")
    direct.invoke("todowrite")
    assert not direct.deliver().get("delivered")
    assert page(stage="已验证")["total"] == 1
    assert page()["total"] == 1
    assert page("records")["total"] == 2


def test_last_unverified_call_cannot_erase_prior_proof_in_card(direct):
    from plugins.tool_runtime.runtime import capability_learning as learning

    direct.start("新建 a.txt 内容为“ok”")
    direct.invoke("write", path="a.txt", content="ok", description="创建")
    sample = direct.deliver()
    learning._store(direct.events._direct_run.scope, dict(sample, complete=False, delivered=False, check="observed"))
    (card,) = page(stage="已验证")["rows"]
    assert card["calls"] == 2 and card["verified"] == card["attempts"] == 1


def test_diagnostics_cannot_evict_proof_from_recommendation_window(direct):
    import sqlite3
    from contextlib import closing

    from plugins.tool_runtime.runtime import capability_learning as learning

    direct.start("新建 a.txt 内容为“ok”")
    direct.invoke("write", path="a.txt", content="ok", description="创建")
    direct.deliver()
    direct.start("新建 b.txt 内容为“ok”")
    direct.invoke("read", path="a.txt")
    with closing(sqlite3.connect(direct.path)) as db, db:
        db.executemany(
            "INSERT INTO observations(scope,stamp,sample) SELECT scope,stamp,sample FROM observations WHERE id=?",
            [(2,)] * 256,
        )
    ((_, event),) = learning._history(direct.events._direct_run.scope)
    assert event["complete"] and event["delivered"]
    assert page("records")["total"] == 258
    assert page(stage="已验证")["total"] == 1
