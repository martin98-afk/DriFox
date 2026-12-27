"""运行时审计不能改变宿主回复，工具租约仅对原审批目标生效。"""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import orjson
import pytest

from fox_runtime import EngineEvent, EventType
from fox_runtime.governance import BoundAudit, RunJournal, projection, reference
from plugins.conversation_engine.core.workers import runtime_audit
from plugins.conversation_engine.contracts.agent_runtime import AgentTurn, AgentStep
from plugins.conversation_engine.registries.agent_runtime_registry import runtime_options, AgentRuntimeRegistry
from tools.eol_guard import write_text_keep_eol


def start(sid="private-session", run="run-1"):
    audit = BoundAudit(sid, "private-turn")
    audit.event(EngineEvent(EventType.RUN_STARTED, sid, run, 1, agent_id="fox-runtime"))
    audit.event(EngineEvent(EventType.MODEL_STARTED, sid, run, 2, agent_id="fox-runtime"))
    return audit


def test_ledger_preserves_duplicates_and_proves_schema_coverage():
    a = ("user", "", "a", 2)
    src = [a, a, ("assistant", "", "original", 14)]
    dst = [a, ("assistant", "", "compact", 3), a]
    ledger = projection("send", "s", src, dst, [("tool_schema", "", "signature", 6)], "tier")
    ledger.validate()
    assert (ledger.input_tokens, ledger.output_tokens, ledger.request_tokens) == (18, 7, 13)
    assert [r.transformation for r in ledger.routes] == ["kept", "projected", "kept", "dropped"]
    assert ledger.routes[0].sources != ledger.routes[2].sources
    assert ledger.level.value == "opaque"
    assert ledger.request_routes[-1].transformation == "schema"
    ledger.request_routes.pop()
    with pytest.raises(ValueError):
        ledger.validate()


@pytest.mark.parametrize("bad", ["tool", "agent", "run", "session", "step", "target", "expired", "closed"])
def test_one_shot_scope_and_revocation(bad):
    a = start()
    a.request("call", "read", "target")
    a.decide("call", "read", "target", "approved")
    key = ("call", "read")
    if bad == "agent":
        a.agent_id = "other"
    elif bad == "run":
        a.run_id = "other"
    elif bad == "session":
        a.session = "other"
    elif bad == "step":
        a.step += 1
    elif bad == "expired":
        a.grants[key] = replace(a.grants[key], expires_at=time.time() - 1)
    elif bad == "closed":
        a.finish("cancelled")
    with pytest.raises(PermissionError):
        a.consume("call", "edit" if bad == "tool" else "read", "other" if bad == "target" else "target")


def test_permission_reject_deadline_and_concurrent_single_consumer():
    a = start()
    for state, deadline in (("denied", None), ("cancelled", None), ("approved", time.monotonic() - 1)):
        a.request("t", "read", "s")
        a.decide("t", "read", "s", state, deadline=deadline)
        with pytest.raises(PermissionError):
            a.consume("t", "read", "s")
    a.request("u", "read", "s")
    a.decide("u", "read", "s", "approved")

    def attempt(_):
        try:
            a.consume("u", "read", "s")
            return True
        except PermissionError:
            return False

    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(attempt, range(16))) == 1


def test_binding_tracks_symlink_target_and_workspace(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    write_text_keep_eol(a, "first")
    write_text_keep_eol(b, "second")
    link = tmp_path / "link"
    try:
        link.symlink_to(a)
    except OSError:
        pytest.skip("当前环境不支持创建符号链接")
    w = SimpleNamespace(
        session_id="test", tool_executor=SimpleNamespace(runtime_target=lambda sid, name: ("role", str(tmp_path), name))
    )
    args = {"path": "link", "content": "new"}
    target = runtime_audit.scope(w, args)
    assert runtime_audit.scope(w, dict(reversed(list(args.items())))) == target
    link.unlink()
    link.symlink_to(b)
    assert runtime_audit.scope(w, args) != target
    assert runtime_audit.scope(w, {"path": "link", "content": "else"}) != target


def test_evidence_graph_nested_children_visibility_and_privacy(tmp_path):
    a = start()
    a.request("parent", "dispatch", "a")
    a.request("child", "read", "b", parent="parent", resources=runtime_audit.targets({"path": "secret-directory"}))
    runtime_audit.result(a, "child", "read", True, "secret-file-text")
    runtime_audit.result(
        a, "parent", "dispatch", True, "secret-result", {"task_id": "secret-child"}, [{"path": "private"}]
    )
    runtime_audit.result(a, "hidden", "read", True, "not-visible")
    msgs = [{"role": "tool", "tool_call_id": "parent", "content": "secret-result"}]
    runtime_audit.project(a, "send", msgs, msgs, [{"function": {"name": "read"}}], policy="test")
    a.answer(runtime_audit.fingerprint("private-answer"))
    a.finish("completed")
    data = a.export()
    journal = RunJournal(tmp_path / "audit.db", encode=orjson.dumps)
    try:
        journal.put(a.export(native=True))
        restored = journal.get(journal.previous("private-session"))
        assert json.loads(json.dumps(data)) == restored
        assert journal.previous("unrelated") == ""
        raw = json.dumps(restored)
        assert not any(word in raw for word in ("secret-", "private-", "not-visible"))
        edges = data["evidence"]["edges"]
        assert any(e["relation"] == "nested" for e in edges)
        assert {n["kind"] for n in data["evidence"]["nodes"]} >= {"path", "subtask", "artifact", "answer"}
        assert [e["source"] for e in edges if e["relation"] == "in_context"] == [a.results["parent"].node_id]
        assert [event["seq"] for event in data["events"]] == list(range(1, len(data["events"]) + 1))
    finally:
        journal.close()


def test_fox_journal_reload_temporary_and_read_only_failure(tmp_path, monkeypatch):
    runtime_options()
    driver = AgentRuntimeRegistry.get_instance().drivers()["fox-runtime"]
    mod = driver.run.__func__.__globals__
    root = Mock(return_value=tmp_path)
    monkeypatch.setitem(mod, "caps_for", lambda *a, **kw: root)

    def run(temp=False):
        turn = AgentTurn(
            "saved",
            lambda: AgentStep("answer", usage={"prompt_tokens": 12}),
            lambda: False,
            lambda: False,
            lambda: False,
            temporary=temp,
        )
        driver.run(turn)
        audit = turn.audit
        assert turn.done and isinstance(audit, BoundAudit) and audit.closed
        return audit.run_id

    run(True)
    root.assert_not_called()
    first = run()
    second = run()
    db = RunJournal(tmp_path / "plugin_data" / "fox-runtime" / "runs.sqlite3")
    try:
        assert db.previous("saved") == second
        earlier, later = db.get(first), db.get(second)
        assert later and later["parent_run_id"] == first
        assert earlier and earlier["session"] == reference("saved")
        assert any(e.get("reported") == {"prompt_tokens": 12} for e in earlier["events"])
    finally:
        db.close()
    root.side_effect = OSError("read only")
    run()


def test_worker_approval_binds_before_effects_and_rejects_retarget(tmp_path):
    from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker

    executor = SimpleNamespace(_backend=None, runtime_target=lambda sid, name: ("role", str(tmp_path), name))
    w = OpenAIChatWorker([], [], {"模型名称": "local-test"}, session_id="s", tool_executor=executor)
    w._host_permission = Mock(return_value=True)
    w._backup_delete_targets = Mock()
    w._agent_turn = AgentTurn("s", lambda: None, lambda: False, lambda: False, lambda: False)
    w._agent_turn.bind_audit(start())
    assert w._check_permission("edit", {"path": "a"}, "id", "round", [])
    with pytest.raises(PermissionError):
        w._execute_tool("edit", {"path": "b"}, "id")
    w._backup_delete_targets.assert_not_called()


def test_legacy_and_compact_record_queries_match(tmp_path):
    from tools.fox_audit import runs, summary

    db = RunJournal(tmp_path / "runs.sqlite3", encode=orjson.dumps)
    try:
        expected = {}
        for run in ("r1", "r2"):
            a = start(run=run)
            for n in range(4):
                src = [("user", "", "x", 11)] * (n + 1)
                a.project("send", src, src, [], policy="test")
            a.finish("completed")
            db.put(a.export(native=True))
            expected[run] = json.loads(json.dumps(a.export()))
        parsed = list(runs(db.path, session="private-session", limit=1))
        assert summary(parsed[0])["sends"] == 4 and parsed[0]["run_id"] == "r2"
        assert not list(runs(db.path, session="other"))
        assert len(list(runs(db.path, run="r1"))) == 1
        assert parsed[0] == expected["r2"]
    finally:
        db.close()


def test_runtime_target_resolves_alias_and_preserves_role(tmp_path):
    worker = SimpleNamespace(
        session_id="test",
        tool_executor=SimpleNamespace(
            runtime_target=lambda sid, name: (
                "review",
                str(tmp_path),
                "mcp__test__search" if name == "search" else name,
            )
        ),
    )
    args = {"query": "x"}
    stamp = runtime_audit.scope(worker, args, "search")
    assert runtime_audit.scope(worker, args, "mcp__test__search") == stamp
    assert runtime_audit.scope(worker, args, "mcp__other__search") != stamp
    worker.tool_executor.runtime_target = lambda sid, name: ("changed", str(tmp_path), "mcp__test__search")
    assert runtime_audit.scope(worker, args, "search") != stamp
