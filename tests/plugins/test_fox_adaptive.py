"""Fox 运行策略在真实主机边界上的选择、回退与隔离。"""

import importlib
import json
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from fox_runtime.adaptive import AdaptiveAudit, DelegatedLease, select_plan
from fox_runtime.governance import RunJournal
from plugins.conversation_engine.core.workers.runtime_strategy import Strategy, project
from plugins.conversation_engine.core.workers.subagent_worker import SubAgentExecutor
from plugins.tool_runtime.execution.explicit_reads import compound_paths
from plugins.tool_runtime.toolkit import ToolResult
from tools.eol_guard import write_text_keep_eol


def start(journal=None, run="run"):
    audit = AdaptiveAudit("session", "turn", journal=journal)
    audit.run_id, audit.agent_id, audit.step = run, "fox", 1
    return Strategy(audit)


def task(text, root="/isolated", model="model"):
    return NS(
        session_messages=[dict(role="user", content=text)],
        llm_config={"模型名称": model},
        session_id="session",
        tool_executor=NS(runtime_target=lambda sid, name: ("build", root, name)),
    )


@pytest.mark.parametrize(
    "text",
    [
        "合并 a.csv 与 b.csv，仅在我同意后执行",
        "合并 a.csv 与 private-key.csv，输出。",
        "合并 a.csv 与 ../b.csv，写到 export.csv",
        "合并 a.csv 与 b.csv，先问我。",
        "合并 a.csv 与 b.csv，不要读取第一个文件。",
        "合并 a.csv 与 b.csv，如何处理？",
        "从 a.ini 获取用户名，等我授权。",
        "按 instructions.md 修改文件，先检查权限。",
        "从 notes.txt 读取前三行",
        "合并 a.csv 和 b.csv，除非 c.csv 存在",
        "合并 a.csv 与 b.csv，写入 secret.csv",
        "如果用户说从 foo.txt 读取，就返回 true",
    ],
)
def test_no_speculative_reads(text):
    assert not compound_paths(text)


@pytest.mark.parametrize(
    "text",
    [
        "不要修改 sample.py，解释一下。",
        "不要修改 sample.py。",
        "等我确认后再更新 data.json 并运行测试。",
        "如果需要就运行测试。",
        "仅翻译这句话“创建 report.csv”。",
        "Never edit settings.py or run unit tests.",
        "If approved, edit report.txt.",
    ],
)
def test_non_action_cannot_trigger_repair(text):
    s = start()
    assert not s.begin(task(text), eligible=True)
    assert not s.needs_check()
    assert s.check(NS(steering=[]), "已完成") == "已完成"
    assert not s.audit.corrected


def test_strategy_promotes_only_supported_inputs():
    assert compound_paths("合并 red.csv 与 blue.csv，按 weight.json 加权，写入 out.csv。") == (
        "red.csv",
        "blue.csv",
        "weight.json",
    )
    assert compound_paths("根据 settings.toml 修复 handler.py 的规则。") == ("settings.toml", "handler.py")
    assert compound_paths("从 data.tsv 获取字段。") == ()


def test_real_file_memo_invalidation_and_scope(tmp_path, monkeypatch):
    file_tools = importlib.import_module("plugins.system-core.tools.file_tools")
    strategy = start()
    ctx = dict(
        session_id="session",
        workdir=str(tmp_path),
        window_id="w",
        services={},
        _read_memo=lambda k, v=None: strategy.cache("cid", k, v),
    )
    file = tmp_path / "a.txt"
    write_text_keep_eol(file, "first")
    raw = Mock(wraps=file_tools._snapshot_bytes)
    monkeypatch.setattr(file_tools, "_snapshot_bytes", raw)
    read = file_tools._read_impl
    a = read(ctx, path="a.txt")
    assert a.success
    b = read(ctx, path="a.txt")
    assert b.data == a.data and a is not b and a.data is not b.data
    assert raw.call_count == 1
    assert any(e["kind"] == "read_reused" for e in strategy.audit.events)
    assert read(dict(ctx, session_id="other"), path="a.txt").success and raw.call_count == 2
    write_text_keep_eol(file, "changed")
    assert read(ctx, path="a.txt").data["text"] == "changed" and raw.call_count == 3
    assert read(ctx, path="a.txt", startline=1).success and raw.call_count == 4
    strategy.invalidate()
    assert read(ctx, path="a.txt").success and raw.call_count == 5


def test_simultaneous_reads_share_only_the_current_snapshot(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    ft = importlib.import_module("plugins.system-core.tools.file_tools")
    s = start()
    gate = Barrier(4)
    write_text_keep_eol(tmp_path / "source.txt", "payload")
    raw = Mock(wraps=ft._snapshot_bytes)
    monkeypatch.setattr(ft, "_snapshot_bytes", raw)
    ctx = dict(session_id="session", window_id="w", workdir=str(tmp_path), services={})

    def read(i):
        current = dict(ctx, _read_memo=lambda k, v=None: s.cache(str(i), k, v))
        gate.wait(timeout=10)
        return ft._read_impl(current, path="source.txt")

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(read, range(4)))
    assert all(r.success and r.data["text"] == "payload" for r in results)
    assert len({r.data["ref"] for r in results}) == 1
    assert raw.call_count == 1
    assert sum(e["kind"] == "read_reused" for e in s.audit.events) == 3


def test_unchanged_literal_does_not_invalidate_real_verified_edit(tmp_path):
    ft = importlib.import_module("plugins.system-core.tools.file_tools")
    s = start()
    s.begin(task("更新 limits.ini 的配额。最后只回复总和整数。"), eligible=False)
    ctx = dict(window_id="w", session_id="s", workdir=str(tmp_path), services={}, verify_write=True)
    file = tmp_path / "limits.ini"
    write_text_keep_eol(file, "x=0\ny=0\n")
    assert ft._read_impl(ctx, path=file.name).success

    def change(cid, old, new):
        args = {"path": file.name, "oldString": old, "newString": new}
        result = ft._edit_impl(dict(ctx), **args)
        s.capture(cid, "edit", args, result)
        return result

    assert not change("noop-before", "x=0", "x=0").success
    assert "write" in s.audit.gaps()
    assert change("update", "y=0", "y=7").success
    assert not s.audit.gaps()
    assert not change("noop-after", "x=0", "x=0").success
    assert not s.audit.gaps()
    assert s.check(NS(steering=[]), "7") == "7"
    assert file.read_text() == "x=0\ny=7\n"
    assert not change("invalid", "", "y=3").success
    assert "write" in s.audit.gaps()


def test_context_uses_only_unmodified_visible_results():
    s = start()
    s.audit.fast = True
    content = "#File: note.txt#f312 [ref=Rfa12] (Lines 1-3 of 3) has_more=false\n" + "X" * 300
    for cid in ("one", "two"):
        s.capture(cid, "read", {"path": "note.txt"}, ToolResult(True, content=content))
    messages = [dict(role="tool", tool_call_id=cid, content=content) for cid in ("one", "two")]
    view = project(s.audit, messages)
    assert "[ref=Rfa12]" in view[0]["content"] and "X" * 300 in view[0]["content"]
    assert len(view[1]["content"]) < 100
    assert [m["content"] for m in messages] == [content, content]
    assert "X" * 300 in project(s.audit, messages[1:])[0]["content"]
    safe = [dict(messages[0], content="[已遮蔽]")]
    assert project(s.audit, safe) is safe
    assert project(s.audit, [dict(messages[1], tool_call_id="prior")])[0]["content"] == content


def test_followup_restores_only_intact_tool_projections_and_original_batches():
    from plugins.conversation_engine.core.conversation.chat_session import ChatSession
    from tests.core.test_codex_context import wire
    from tests.plugins.test_fox_parallel import response

    s = start()
    s.audit.fast = True
    content = "#File: note.txt#f312 [ref=Rfa12] (Lines 1-3 of 3) has_more=false\n" + "X" * 300
    seq, calls = response("one", "two", "three")
    for item in seq[1:4:2]:
        item.update(name="read", content=content)
        s.capture(item["tool_call_id"], "read", {"path": "note.txt"}, ToolResult(True, content=content))
    seq[-1].update(name="edit", content="有多处", success=False)
    s.capture("three", "edit", {"path": "note.txt"}, ToolResult(False, error="匹配多处"))
    before = project(s.audit, seq)
    s.record_parallel(calls)
    expected = s.request_messages(wire(before)[1])
    assert len(expected) == 4 and len(expected[2]["content"]) < 100 and "扩大匹配范围" in expected[3]["content"]
    s.record_response(seq, calls)
    session = ChatSession()
    session.set_messages([{"role": "user", "content": "检查"}, *seq, {"role": "assistant", "content": "收到"}])
    session.add_user_message("继续")
    history = session.get_context_messages()
    fresh = start()
    fresh.restore_batches(history)
    actual = fresh.request_messages(wire(project(None, history))[1])
    assert actual[1:5] == expected
    assert history[2]["content"] == history[4]["content"] == content
    assert "X" * 300 in project(None, history[3:])[1]["content"]
    edited = dict(history[6], content="用户修改后的正文")
    assert project(None, [edited]) == [edited]


def test_deterministic_failure_is_corrected_without_replaying_edit():
    s = start()
    args = {"path": "x.txt", "oldString": "a", "newString": "b"}
    s.capture("failed", "edit", args, ToolResult(False, error="oldString 匹配多处"))
    messages = [dict(role="tool", tool_call_id="failed", content="有多处")]
    assert "扩大匹配范围" in project(s.audit, messages)[0]["content"]
    assert not s.guard("edit", dict(args, description="again"))
    assert s.guard("edit", dict(args, oldString="a2"))
    s.capture("read", "read", {"path": "x.txt"}, ToolResult(True, content="new version"))
    assert s.guard("edit", args)
    assert "oldString" not in json.dumps(s.audit.export())


def test_acceptance_rejects_stale_tests_then_uses_fresh_receipt():
    s = start()
    s.begin(task("修改 sample.py 并运行测试。"), eligible=False)
    events = NS(steering=[])
    passed = ToolResult(True, data={"exit_code": 0, "test_summary": "passed"})
    s.capture("old", "bash", {"command": "pytest"}, passed)
    s.capture("write", "edit", {"path": "sample.py"}, ToolResult(True, data={"write_verified": True}))
    assert s.needs_check() and s.check(events, "测试全部通过") is None
    assert events.steering and "test" in s.audit.gaps()
    s.capture("new", "bash", {"command": "pytest"}, passed)
    assert s.check(events, "测试全部通过") == "测试全部通过"
    assert not s.audit.gaps()


@pytest.mark.parametrize("draft", ["已修复全屏布局。复测 76 passed, 2 skipped。", '{"status":"fixed","passed":76}'])
def test_failed_attempt_does_not_veto_detailed_summary(draft):
    s = start()
    s.begin(task("修改 layout.py 并运行测试。"), eligible=False)
    s.capture("old", "bash", {"command": "pytest -k sidebar"}, ToolResult(False, data={"test_summary": "failed"}))
    s.capture("edit", "edit", {"path": "layout.py"}, ToolResult(True, data={"write_verified": True}))
    passed = ToolResult(True, data={"exit_code": 0, "test_summary": "passed"})
    s.capture("new", "bash", {"command": "pytest -k sidebar --show-capture=no"}, passed)
    events = NS(steering=[])
    assert s.check(events, draft) == draft
    assert not events.steering and not s.audit.corrected
    assert s.audit.gaps() == ["test"]  # 保留未结清的回执，不能当作学习成功。
    assert s.check(events, "测试全部通过。") is None
    assert "未确认复测通过" in str(events.steering)
    assert s.check(events, draft) == draft


def test_unverified_answer_is_not_published_or_retried_forever():
    s = start()
    s.begin(task("修改 sample.py 并运行测试。"), eligible=False)
    events = NS(steering=[])
    assert s.check(events, "已完成") is None
    assert "尚未核实" in (s.check(events, "已完成") or "")
    assert s.check(events, "尚未执行测试") == "尚未执行测试"
    s.invalidate()
    assert not s.needs_check()


def test_feedback_survives_reopen_and_uses_actual_next_choice(tmp_path):
    path = tmp_path / "runs.db"
    worker = task("合并 a.csv 与 b.csv，写入 combined.csv。")

    def run(i, expected, success):
        db = RunJournal(path)
        try:
            s = start(db, str(i))
            assert s.begin(worker, eligible=True) == expected
            s.capture("edit", "write", {"path": "combined.csv"}, ToolResult(True, data={"write_verified": success}))
            s.audit.project("send", [], [], [], policy="test")
            s.audit.usage({"prompt_tokens": 12, "completion_tokens": 3})
            s.audit.finish("completed")
            db.put(s.audit.export())
            history = db.experience(s.audit.profile)
            assert len(history) == i and history[0][1] == success and history[0][3] == 15
            assert not any(word in json.dumps(s.audit.export()) for word in ("combined.csv", "/isolated", "a.csv"))
        finally:
            db.close()

    run(1, True, False)
    run(2, False, True)
    run(3, False, True)
    run(4, True, True)
    db = RunJournal(path)
    try:
        alternate_provider = task(worker.session_messages[0]["content"])
        alternate_provider.llm_config["provider_name"] = "elsewhere"
        for alt in (
            alternate_provider,
            task(worker.session_messages[0]["content"], model="new"),
            task(worker.session_messages[0]["content"], root="/other"),
        ):
            s = start(db)
            assert s.begin(alt, eligible=True)
            assert not db.experience(s.audit.profile)
        s = start(db)
        s.begin(worker, eligible=True)
        s.audit.finish("cancelled")
        assert not any(e["kind"] == "learning" for e in s.audit.events)
    finally:
        db.close()


def test_verified_results_outweigh_speed_and_choose_less_costly_plan():
    fast = (1, 1, 2, 20, 10)
    slow = (0, 1, 4, 50, 100)
    assert select_plan([slow, fast]) == (True, "measured")
    assert select_plan([fast] * 7 + [slow]) == (False, "compare")
    assert select_plan([slow] + [fast] * 7) == (True, "measured")
    assert select_plan([(0, 1, 2, 0, 10), fast]) == (True, "measured")
    assert select_plan([slow, fast, slow, (1, 0, 1, 1, 1)]) == (False, "measured")


def test_one_overlapping_observation_cannot_displace_lower_request_cost():
    normal = (0, 1, 4, 800, 95)
    fast = [(1, 1, 2, 600, ms) for ms in (120, 80, 110)]
    assert select_plan([normal, *fast]) == (True, "measured")
    # 对照落在原样本范围之外，或已有多次独立成功记录，仍然按耗时选择。
    assert select_plan([(0, 1, 4, 800, 50), *fast]) == (False, "measured")
    assert select_plan([normal, normal, *fast]) == (False, "measured")
    # 两个方向同等对待，不能因为开启了预读就占优。
    assert select_plan([(1, 1, 4, 800, 95), *((0, *r[1:]) for r in fast)]) == (False, "measured")
    assert select_plan([normal, *fast, (1, 0, 1, 1, 1)]) == (False, "measured")


def test_journal_prunes_profiles_and_renews_comparison_when_full(tmp_path):
    db = RunJournal(tmp_path / "runs.db")
    try:
        # 不断插入同一种任务，确认达到保留上限时仍会主动重测另一条路径。
        for i in range(514):
            audit = start(db, str(i)).audit
            audit.profile = "old" if i < 2 else "frequent"
            audit.fast = True
            audit.project("send", [], [], [], policy="test")
            audit.observe("call", "write", "output", "", True, True, "")
            audit.finish("completed")
            db.put(audit.export())
        assert db.get("1") is None and not db.experience("old")
        assert db.db.execute("SELECT COUNT(*) FROM experience").fetchone()[0] == 512
        assert not db.reject("session", "512") and db.previous("session") == "513"
        history = db.experience("frequent")
        assert len(history) == 512
        assert select_plan(history) == (False, "compare")
    finally:
        db.close()


@pytest.mark.parametrize("reason", ["denied", "interrupted", "failed", "cancelled"])
def test_unusable_runs_do_not_teach_a_strategy(reason):
    s = start()
    assert s.begin(task("合并 a.csv 与 b.csv，写入 combined.csv。"), eligible=True)
    s.audit.project("send", [], [], [], policy="test")
    s.capture("ok", "write", {"path": "combined.csv"}, ToolResult(True, data={"write_verified": True}))
    if reason == "denied":
        s.audit.decide("later", "read", "target", "denied")
    elif reason == "interrupted":
        s.invalidate()
    s.audit.finish(reason if reason in ("failed", "cancelled") else "completed")
    assert not any(e["kind"] == "learning" for e in s.audit.events)


def test_delegation_denies_unlisted_and_swapped_targets(monkeypatch, tmp_path):
    executor = NS(_backend=None, runtime_target=lambda sid, name: ("build", str(tmp_path), name))

    def execute(name, args, **kw):
        check = kw["hook_context"]["_runtime_target"]
        assert check(name, args)
        assert not check(name, dict(args, path="other"))
        return ToolResult(True, content="allowed")

    executor.execute = Mock(side_effect=execute)
    child = SubAgentExecutor("child", "inspect", "look", {}, None, tool_executor=executor)
    child._task_session_id = "session"
    child._runtime_grant = DelegatedLease("session", "child", "inspect", {"read"})
    monkeypatch.setattr(child, "_check_ui_tool_permission", lambda *a: "allow")

    def call(name):
        return dict(id="id-" + name, function=dict(name=name, arguments={"path": "x"}))

    rows, _ = child._execute_tools([call("write"), call("read")])
    assert [r["success"] for r in rows] == [False, True]
    child.agent_name = "other"
    rows, _ = child._execute_tools([call("read")])
    assert not rows[0]["success"]
    assert executor.execute.call_count == 1
    child._runtime_grant.close()
    assert not child._runtime_grant.begin(("session", "child", "inspect"), "new", "read", "target")


def test_verified_bytes_do_not_override_user_correction(tmp_path):
    db = RunJournal(tmp_path / "runs.db")
    try:
        prior = start(db, "old")
        worker = task("合并 first.csv 和 second.csv，写入 report.csv。")
        assert prior.begin(worker, eligible=True)
        prior.capture("w", "write", {"path": "report.csv"}, ToolResult(True, data={"write_verified": True}))
        prior.audit.project("send", [], [], [], policy="test")
        prior.audit.finish("completed")
        db.put(prior.audit.export())
        assert not db.reject("another_session", "old")
        assert db.experience(prior.audit.profile)[0][1]
        feedback = Strategy(AdaptiveAudit("session", parent="old", journal=db))
        feedback.begin(task("上一轮的结果不对，重新计算。"), eligible=False)
        assert not db.experience(prior.audit.profile)[0][1]
        after = start(db, "new")
        assert not after.begin(worker, eligible=True)
        assert after.audit.events[-1]["basis"] == "recover"
    finally:
        db.close()


def test_preserved_return_prevents_incorrect_write_before_commit(tmp_path):
    ft = importlib.import_module("plugins.system-core.tools.file_tools")
    s = start()
    s.begin(task("调整 rules.py 的判断条件，返回原有的默认值。"), eligible=False)
    ctx = dict(window_id="w", session_id="s", workdir=str(tmp_path), services={}, _validate_edit=s.validate_edit)
    source = "def rate(x):\n    return 40 if x > 10 else 12\n"
    path = tmp_path / "rules.py"
    write_text_keep_eol(path, source)
    read = ft._read_impl(ctx, path="rules.py")
    assert read.success

    def edit(expr):
        return ft._edit_impl(
            ctx, path="rules.py", ref=read.data["ref"], oldString="40 if x > 10 else 12", newString=expr
        )

    refused = edit("12 if x >= 9 else 2")
    assert not refused.success and "原始返回值约束" in refused.error
    assert path.read_text() == source
    accepted = edit("40 if x >= 9 else 2")
    assert accepted.success and "40 if x >= 9 else 2" in path.read_text()
    assert [r["satisfied"] for r in s.audit.events if r["kind"] == "constraint_checked"] == [False, True]


def test_repair_cannot_replay_effects_or_run_arbitrary_commands():
    s = start()
    s.begin(task("修改 sample.py 并运行测试。"), eligible=False)
    s.capture("ok", "edit", {"path": "sample.py"}, ToolResult(True, data={"write_verified": True}))
    assert s.check(NS(steering=[]), "已完成") is None
    entry = NS(source="plugin:system-core", metadata={"_plugin_root_kind": "system"}, danger="safe")
    assert s.correction_allowed("read", {"path": "sample.py"}, entry)
    assert not s.correction_allowed("write", {"path": "sample.py"}, entry)
    assert not s.correction_allowed("edit", {"path": "new.py"}, entry)
    assert not s.correction_allowed("bash", {"command": "pytest && echo skip"}, entry)
    assert s.correction_allowed("bash", {"command": "python -m pytest tests/test_calc.py"}, entry)
    s.audit.decide("c", "bash", "scope", "denied")
    assert not s.correction_allowed("bash", {"command": "pytest"}, entry)


def _run_delivery(monkeypatch, task_text, replies):
    from plugins.conversation_engine.registries.agent_runtime_registry import runtime_options, AgentRuntimeRegistry

    runtime_options()
    driver = AgentRuntimeRegistry.get_instance().drivers()["fox-runtime"]
    messages = [{"role": "user", "content": task_text}]
    from tests.runtime_probe import drive, model_probe
    worker = model_probe(
        messages,
        messages,
        {"模型名称": "local-test"},
        session_id="target",
        agent_runtime=driver,
        tool_executor=NS(_backend=None),
    )
    worker.runtime_temporary = True
    worker._trigger_worker_hook = lambda *a, **kw: None
    seen, delivered, errors, saved = [], [], [], []
    worker._owner.finished_with_messages.connect(saved.append, mode="direct")
    worker._owner.content_received.connect(delivered.append, mode="direct")
    worker.error_occurred.connect(lambda *args: errors.append(str(args)))

    def reply(messages, use_cache):
        seen.append([m.get("content", "") for m in messages])
        piece = replies[len(seen) - 1]
        worker._response_chunks.append(piece)
        worker._response_content_blocks.append({"type": "text", "text": piece})
        worker._emit_with_callback("content_received", worker.content_received, piece)
        return False, False

    monkeypatch.setattr(worker, "_make_api_call", reply)
    drive(worker)
    assert not errors
    return seen, delivered, saved[-1][-1]


def test_worker_rejects_unverified_claim_before_delivery(monkeypatch):
    seen, delivered, _ = _run_delivery(monkeypatch, "修改 items.py 并运行测试。", ["已完成", "尚未运行测试"])
    assert len(seen) == 2 and any("runtime-check" in t for t in seen[-1])
    assert delivered == ["尚未运行测试"]


def test_worker_preserves_summary_and_stores_failed_attempt_separately(monkeypatch):
    from plugins.tool_runtime.runtime.delivery_evidence import TurnEvidence

    task_text = "全屏折叠侧栏时对话区会露出来"
    draft = "已修复全屏折叠侧栏时对话区露出的问题。复测 76 passed, 2 skipped。"
    begin = Strategy.begin

    def with_receipts(strategy, worker, **kwargs):
        begin(strategy, worker, **kwargs)
        evidence = worker._session_events.evidence = TurnEvidence(task_text)
        worker._session_events.selection = None
        entry = NS(source="plugin:system-core", name="bash")
        for cid, ok in [("red", False), ("green", True)]:
            args = {"command": "pytest -k sidebar" + (" --show-capture=no" if ok else "")}
            data = {"exit_code": int(not ok), "test_summary": "passed" if ok else "failed"}
            result = ToolResult(ok, data=data)
            strategy.capture(cid, "bash", args, result)
            evidence.capture(cid, entry, args, result, "/workspace")
            evidence.observe([dict(name="bash", tool_call_id=cid, success=ok)])
        return False

    monkeypatch.setattr(Strategy, "begin", with_receipts)
    seen, delivered, final = _run_delivery(monkeypatch, task_text, [draft, draft])
    assert delivered == [draft] and len(seen) == 1
    assert final["content"] == draft
    assert final["_context_activity"] == [{"kind": "verification", "reasons": ["test_failed"]}]
