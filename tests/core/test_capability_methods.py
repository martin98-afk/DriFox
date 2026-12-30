"""任务级学习通过真实执行器和隔离数据库验证，用户无需打分。"""

import json
import shlex
import sys
from uuid import uuid4

import pytest

from plugins.tool_runtime.runtime.capability_experience import records
from drifox_zero import sdk
from plugins.conversation_engine.session_events import TurnEvents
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
    from plugins.conversation_engine.core.conversation.chat_session import ChatSession
    from tests.core.test_capability_hint import _worker

    learn_switch(direct)
    prepared, _ = _worker(direct, "返回 JSON 字段 total 的原值")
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
    worker._owner.finished_with_messages.connect(session.set_messages, mode="direct")
    worker._owner.error_occurred.connect(errors.append, mode="direct")
    drive(worker)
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


def test_statistical_learning_respects_both_requested_field_and_source(direct):
    from plugins.tool_runtime.runtime import capability_learning as learning

    direct.add("primary", "查询项目快照", lambda: sdk.ToolResult(True, content='{"version":"v3"}'))
    direct.add("secondary", "查询项目快照", lambda: sdk.ToolResult(True, content='{"status":"ready"}'))
    direct.start("查询项目快照并返回 JSON 字段 version 的原值")
    direct.invoke("secondary")
    direct.invoke("primary")
    assert direct.deliver("v3")["complete"]

    scope = direct.events._direct_run.scope
    revisions = {tuple(e["key"]): e["revision"] for _, e in learning._history(scope)}

    def feedback(query):
        return learning._recommend(scope, [learning._vector(query, scope)], revisions.get)

    same = feedback("请帮我查询项目快照并返回 JSON 字段 version")
    assert same.weights[0]["tool", "primary"] > 0
    assert same.weights[0]["tool", "secondary"] < 0
    for different in (
        "查询项目快照并返回 JSON 字段 status 的原值",
        "查询历史项目快照并返回 JSON 字段 version 的原值",
        "查询项目快照并返回 JSON 字段 version 的上月值",
    ):
        changed = feedback(different)
        assert not changed.weights[0] and not changed.reflection
        direct.start(different)
        assert not direct.notes
    assert "项目快照并返回".encode() not in direct.path.read_bytes()


def recall(direct, **args):
    result = direct.call("tool_search", mode="experience", **args)
    assert result.success, result.error
    return result.content


def test_on_demand_recall_is_small_revocable_and_is_not_itself_reuse(direct, monkeypatch):
    from plugins.tool_runtime.runtime import capability_learning as learning

    card = learn_switch(direct)
    monkeypatch.setattr(learning, "_prior_advice", lambda *_: "")
    direct.start("返回 JSON 字段 total 的原值")
    before = direct.path.read_bytes()
    result = recall(direct, queries=["total"], checks=[""], tool_names=[], schema_path="")
    assert "已验证" in result and "correct" not in result and len(result) <= 240
    token = result.split()[0]
    detail = recall(direct, experience_id=token)
    assert "correct" in detail and "89374" not in detail and len(detail) <= 400
    assert before == direct.path.read_bytes() and page()["rows"][0]["reused"] == 0
    direct.invoke("correct")
    assert direct.deliver("89374")["method"]["reused"]
    direct.start("返回 JSON 字段 total 的原值")
    token = recall(direct, queries=["total"]).split()[0]
    page(lesson=card["id"], mode="pause")
    assert "correct" not in recall(direct, experience_id=token)
    page(lesson=card["id"], mode="auto")
    direct.denied.add("correct")
    assert "correct" not in recall(direct, experience_id=token)
    direct.denied.clear()
    direct.start("返回 JSON 字段 price 的原值")
    assert "correct" not in recall(direct, experience_id=token)
    direct.start("返回 JSON 字段 total 的原值")
    assert "correct" in recall(direct, experience_id=token)
    direct.reg.get("correct").description = "新版"
    assert "correct" not in recall(direct, experience_id=token)


def test_grep_read_only_links_actual_hit_and_reuses_after_detail(direct, tmp_path):
    (tmp_path / "main.py").write_bytes(b"def do_work(): pass\n")
    (tmp_path / "other.py").write_bytes(b"# other\n")
    for path in ("other.py", "main.py", "main.py"):
        direct.start("定位任务执行代码")
        if page()["total"]:
            assert "mode=experience" in str(direct.notes)
            token = recall(direct, queries=["定位任务执行代码"]).split()[0]
            detail = direct.call("tool_search", experience_id=token).content
            assert "grep → read" in detail and "同一文件" in detail
        assert direct.invoke("grep", pattern="do_work", path=".").success
        assert direct.invoke("read", path=path).success
        sample = direct.deliver()
        if path == "other.py":
            assert "method" not in sample and not page()["rows"]
        else:
            assert sample["method"]["action"] == "locate" and not sample.get("complete")
    (card,) = page()["rows"]
    assert card["reused"] == 1 and card["verified"] == 0
    assert b"main.py" not in direct.path.read_bytes() and b"do_work" not in direct.path.read_bytes()


@SHELL
def test_same_file_patch_followed_by_green_only_is_a_limited_method(direct, tmp_path):
    prepare(tmp_path)
    direct.start(TASK)
    sample = correct(direct)
    assert sample["method"]["action"] == "tested" and not sample["method"]["proof"]
    (card,) = page()["rows"]
    assert "缺少" in card["effect"] and not card["verified"]
    direct.start(TASK)
    assert "已验证方法" not in str(direct.notes)
    text = recall(direct, queries=["修复滚动异常"])
    assert "待验证" in text
    assert "测试通过" in recall(direct, experience_id=text.split()[0])


def test_legacy_readback_only_projects_a_candidate_in_the_same_trace(direct, tmp_path):
    import sqlite3
    from contextlib import closing

    (tmp_path / "main.py").write_bytes(b"# original\n")
    direct.start("修改文件")
    direct.invoke("read", path="main.py")
    direct.invoke("write", path="main.py", content="# changed", description="写入")
    assert not page()["rows"]
    with closing(sqlite3.connect(direct.path)) as db, db:
        for i, raw in db.execute("SELECT id,sample FROM observations").fetchall():
            row = json.loads(raw)
            for key in ("root", "unit", "artifact", "link", "evidence_version"):
                row.pop(key, None)
            db.execute("UPDATE observations SET sample=? WHERE id=?", (json.dumps(row).encode(), i))
    before = direct.path.read_bytes()
    (card,) = page()["rows"]
    assert card["stage"] == "待验证" and "旧记录" in card["effect"]
    direct.start("修改文件")
    assert not direct.notes
    result = recall(direct, queries=["修改文件"])
    assert "待验证" in result
    token = result.split()[0]
    assert "旧记录" in recall(direct, experience_id=token)
    assert before == direct.path.read_bytes()
    trace = page("process", lesson=card["id"])["rows"][0]["trace"]
    page("records", trace=trace, exclude=True)
    assert not page()["rows"] and "旧记录" not in recall(direct, experience_id=token)
    page("records", trace=trace, exclude=False)
    assert page()["rows"][0]["id"] == card["id"]


def test_parallel_probes_do_not_discard_independent_later_read_and_edit(direct, tmp_path):
    import sqlite3
    from contextlib import closing

    (tmp_path / "app.txt").write_bytes(b"one")
    direct.start("修改文件")
    direct.invoke("read", path="app.txt")
    with closing(sqlite3.connect(direct.path)) as db, db:
        row = dict(direct.latest_sample(), parallel=True)
        db.execute("UPDATE observations SET sample=?", (json.dumps(row).encode(),))
    direct.invoke("read", path="app.txt")
    direct.invoke("edit", path="app.txt", oldString="one", newString="two", description="替换")
    assert direct.deliver()["method"]["action"] == "patch"
    assert not page(stage="已验证")["total"]


def test_long_investigation_keeps_new_target_read_and_late_patch(direct, tmp_path):
    for name in ("setup", "target"):
        (tmp_path / name).write_bytes(b"old")
    direct.start("修改文件")
    for _ in range(24):
        direct.invoke("read", path="setup")
    direct.invoke("read", path="target")
    direct.invoke("edit", path="target", oldString="old", newString="new", description="修改")
    direct.invoke("read", path="setup")
    sample = direct.deliver()
    assert sample["method"]["action"] == "patch"
    assert page("records")["total"] == 18


@pytest.mark.parametrize("restriction", ["role", "disabled", "denied", "child", "restricted"])
def test_reference_must_not_cross_current_access_boundaries(direct, restriction):
    learn_switch(direct)
    direct.start("返回 JSON 字段 total 的原值")
    token = recall(direct, queries=["total"]).split()[0]
    assert "correct" in recall(direct, experience_id=token)
    if restriction == "role":
        direct.ex._current_agent_name = lambda *_: "someone_else"
    elif restriction == "disabled":
        direct.setting.value = False
    elif restriction == "denied":
        direct.denied.add("manage_capabilities")
    elif restriction == "child":
        direct.events.child = True
    else:
        direct.events.allowed_tools = {"tool_search"}
    assert "correct" not in recall(direct, experience_id=token)


def test_lookup_does_not_replace_active_discovery_and_has_a_turn_budget(direct):
    learn_switch(direct)
    direct.start("返回 JSON 字段 total 的原值")
    direct.search("取总数")
    discovery = direct.events._capability_discovery
    token = recall(direct, queries=["total"]).split()[0]
    replies = [recall(direct, experience_id=token) for _ in range(18)]
    assert "上限" in replies[-1] and "correct" in replies[0]
    assert direct.events._capability_discovery is discovery
    direct.start("返回 JSON 字段 total 的原值")
    assert "correct" in recall(direct, experience_id=token)


def test_compact_hint_opens_one_detail_and_new_failure_revokes_it(direct, monkeypatch):
    import re
    from plugins.tool_runtime.runtime import capability_methods as methods

    learn_switch(direct)
    advise = methods.advise
    monkeypatch.setattr(methods, "advise", lambda *args: advise(*args, compact=True))
    direct.start("返回 JSON 字段 total 的原值")
    note = direct.notes[0]["content"]
    assert "correct" not in note
    match = re.search(r'experience_id="([0-9a-f]{16})"', note)
    assert match
    token = match[1]
    assert "correct" in recall(direct, experience_id=token)
    direct.invoke("correct")
    direct.deliver("错了")
    direct.start("返回 JSON 字段 total 的原值")
    assert "correct" not in recall(direct, experience_id=token)
    token = recall(direct, queries=["total"]).split()[0]
    result = recall(direct, experience_id=token)
    assert "暂停沿用" in result and "correct" not in result


def test_lookup_also_supports_tool_only_history_without_claiming_login(direct):
    direct.add("ssh_list_connections", "列出 SSH 连接")
    direct.start("查看已保存的 SSH 连接")
    direct.invoke("ssh_list_connections")
    direct.deliver()
    assert not page()["rows"]
    direct.start("查看已保存的 SSH 连接")
    summary = recall(direct, queries=["查看已保存的 SSH 连接"])
    assert "工具 ·" in summary and "待验证" in summary
    token = summary.split()[0]
    detail = recall(direct, experience_id=token)
    assert "ssh_list_connections" in detail and "无法证明已经登录" in detail
    card = records('{"view":"results"}')["rows"][0]
    records(json.dumps({"view": "results", "lesson": card["id"], "mode": "pause"}))
    assert "ssh_list_connections" not in recall(direct, experience_id=token)


@SHELL
def test_learn_regression_with_new_test_wider_retest_and_later_checks(direct, tmp_path):
    """先加回归用例，失败后仅改产品，同一目标在中途扩大复测中通过。"""
    (tmp_path / "scroll.py").write_bytes(b"value = -100\n")
    (tmp_path / "test_other.py").write_bytes(b"def test_other(): pass\n")
    direct.start(TASK)
    for _ in range(14):
        direct.invoke("read", path="scroll.py")
    assert direct.invoke(
        "write",
        path="test_scroll.py",
        content="from scroll import value\ndef test_scroll(): assert value == 42\n",
        description="补回归",
    ).success
    assert not direct.invoke("bash", command=COMMAND, description="复现").success
    assert not direct.invoke(
        "edit", path="scroll.py", oldString="value = 1", newString="value = 42", description="未命中"
    ).success
    assert direct.invoke(
        "edit", path="scroll.py", oldString="value = -100", newString="value = 42", description="修复"
    ).success
    assert direct.invoke("bash", command=COMMAND + " test_other.py", description="复测").success
    assert direct.invoke("bash", command=COMMAND.replace("test_scroll", "test_other"), description="额外检查").success
    assert direct.invoke("bash", command="echo final", description="收尾").success
    direct.session.messages.append(dict(role="tool", name="memory_write", tool_call_id="remember"))
    sample = direct.deliver()
    assert sample["method"]["proof"] == "regression"
    assert not sample.get("complete")
    (card,) = page(stage="已验证")["rows"]
    assert "仅验证" in card["effect"] and card["tools"] == ["bash", "edit", "bash"]
    assert b"test_scroll.py" not in direct.path.read_bytes() and b"test_other.py" not in direct.path.read_bytes()
    direct.start(TASK)
    assert "已验证方法" in str(direct.notes)


@SHELL
@pytest.mark.parametrize(
    "case",
    [
        "wider",
        "unrelated",
        "changed_launch",
        "skipped",
        "later_write",
        "later_failure",
        "other_failure",
        "missing",
        "changed_test",
        "same_skip",
        "implicit_skip",
        "missing_middle",
    ],
)
def test_regression_requires_clean_coverage_of_every_failure(direct, tmp_path, case):
    (tmp_path / "test_scroll.py").write_bytes(
        b"import pathlib,pytest\ndef test_scroll():\n"
        b"    if pathlib.Path('skip').exists(): pytest.skip()\n"
        b"    assert pathlib.Path('fixed').exists()\ndef test_other(): pass\n"
    )
    (tmp_path / "test_more.py").write_bytes(b"def test_more(): pass\n")
    if case in ("other_failure", "later_failure"):
        (tmp_path / "test_broken.py").write_bytes(b"def test_broken(): assert False\n")
    direct.start(TASK)
    broken = COMMAND.replace("test_scroll.py", "test_broken.py")
    if case == "other_failure":
        assert not direct.invoke("bash", command=broken, description="另一个失败").success
    baseline = COMMAND.removesuffix(" test_scroll.py") if case == "implicit_skip" else COMMAND
    assert not direct.invoke("bash", command=baseline, description="复现").success
    if case == "missing_middle":
        direct.session.messages.append(dict(role="tool", name="edit", tool_call_id="unobserved"))
    if case == "changed_test":
        assert direct.invoke(
            "write", path="test_scroll.py", content="def test_ok(): pass\n", description="替换测试"
        ).success
    path = "skip" if case in ("skipped", "same_skip", "implicit_skip") else "fixed"
    assert direct.invoke("write", path=path, content="ok", description="写入").success
    retest = COMMAND + " test_more.py"
    if case == "unrelated":
        retest = COMMAND.replace("test_scroll.py", "test_more.py")
    if case == "changed_launch":
        retest = retest.replace(" -m pytest", " -B -m pytest")
    if case in ("same_skip", "implicit_skip"):
        retest = baseline
    assert direct.invoke("bash", command=retest, description="复测").success
    if case == "later_write":
        direct.invoke("write", path="another", content="ok", description="又改了文件")
    if case == "later_failure":
        assert not direct.invoke("bash", command=broken, description="后续失败").success
    if case == "missing":
        direct.session.messages.append(dict(role="tool", name="edit", tool_call_id="unobserved"))
        direct.session.messages.append(dict(role="tool", name="memory_write", tool_call_id="remember"))
    direct.deliver()
    assert page(stage="已验证")["total"] == int(case == "wider")


@SHELL
def test_restricted_prompt_can_record_regression_without_proactive_advice(direct, tmp_path):
    prepare(tmp_path)
    direct.start(TASK + "，复测后不要再调用工具")
    assert not direct.invoke("bash", command=COMMAND, description="复现").success
    correct(direct)
    assert page(stage="已验证")["total"] == 1
    direct.start(TASK + "，复测后不要再调用工具")
    assert not direct.notes


def test_restricted_prompt_does_not_teach_a_forbidden_target(direct):
    direct.start("不要新建 proof.txt 内容为“ok”")
    direct.invoke("read", path="proof.txt")
    direct.invoke("write", path="proof.txt", content="ok", description="操作")
    direct.deliver()
    assert page()["total"] == 0


@SHELL
def test_passes_with_skips_do_not_verify_the_test_goal(direct, tmp_path):
    (tmp_path / "test_scroll.py").write_bytes(
        b"import pytest\ndef test_first(): pass\ndef test_second(): pytest.skip()\n"
    )
    direct.start("运行单元测试")
    result = direct.invoke("bash", command=COMMAND, description="复测")
    assert result.success and result.data["pytest_clean_passes"] == 0
    sample = direct.deliver()
    assert sample["check"] == "observed" and not sample.get("complete")
    assert not sample.get("automatic_proof")


@SHELL
def test_explicit_pytest_file_cannot_be_its_own_fix(direct, tmp_path):
    (tmp_path / "checks.py").write_bytes(b"def test_behavior(): assert False\n")
    cmd = COMMAND.replace("test_scroll.py", "checks.py::test_behavior")
    direct.start(TASK)
    assert not direct.invoke("bash", command=cmd, description="复现").success
    assert direct.invoke(
        "write", path="checks.py", content="def test_behavior(): pass\n", description="换掉断言"
    ).success
    assert direct.invoke("bash", command=cmd, description="复测").success
    direct.deliver()
    assert page(stage="已验证")["total"] == 0
