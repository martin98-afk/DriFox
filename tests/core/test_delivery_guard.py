"""在真实执行器边界验证业务幂等与只读核对。"""

import sqlite3
import subprocess
import sys
from importlib import import_module
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from types import SimpleNamespace
from uuid import uuid4

import pytest

from plugins.tool_runtime.runtime.delivery_evidence import TurnEvidence
from drifox_zero import sdk
from plugins.tool_runtime.loaders.plugin_tool_loader import _PluginRegistryProxy
from plugins.conversation_engine.session_events import TurnEvents
from tests.core.test_capability_learning import lab as lab


@pytest.fixture
def service(lab, monkeypatch, tmp_path):
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    lab.ex._workdir = str(tmp_path)
    state = SimpleNamespace(orders=[], attempts=[], fault="", reply="", gate=None, wrong=False)

    def create(ref, value="normal"):
        state.attempts.append(ref)
        time.sleep(0.01)
        if state.fault == "before":
            raise ConnectionResetError("lost before commit")
        if state.fault not in ("blind", "forged"):
            state.orders.append(ref)
        if state.fault == "after":
            raise TimeoutError("lost acknowledgement")
        data = None if state.fault == "blind" else {"delivery": {"id": ref, "state": "complete"}}
        return sdk.ToolResult(True, "accepted", data=data)

    def inspect(ref):
        outcome = state.reply or ("complete" if ref in state.orders else "absent")
        if state.gate:
            state.gate[0].set()
            state.gate[1].wait(2)
        return sdk.ToolResult(
            True, "checked", data={"delivery": {"id": "other" if state.wrong else ref, "state": outcome}}
        )

    proxy = _PluginRegistryProxy(lab.reg, "test")
    for name, impl, relation in [("create", create, {"verify": "inspect"}), ("inspect", inspect, {"for": "create"})]:
        params = {
            "type": "object",
            "properties": {"ref": {"type": "string"}, "value": {"type": "string"}},
            "required": ["ref"],
        }
        assert proxy.register(
            name,
            {"type": "function", "function": {"name": name, "description": name, "parameters": params}},
            impl=impl,
            danger="safe",
            metadata={"delivery_guard": {"key": "ref", **relation}},
        )

    def turn(sid="session-A"):
        state.events = TurnEvents(sid)
        state.events.evidence = TurnEvidence("task")

    def call(name="create", ref="private-ref", **kwargs):
        cid = uuid4().hex
        result = lab.ex.execute(
            name,
            {"ref": ref, **kwargs},
            call_id=cid,
            hook_context={"_session_events": state.events, "session_id": state.events.sid},
        )
        state.events.evidence.observe([{"name": name, "tool_call_id": cid, "success": result.success}])
        return result

    turn()
    state.call, state.turn = call, turn
    return state


def test_same_reference_parallel_and_after_new_turn(service, lab):
    def dispatch(i):
        return lab.ex.execute(
            "create",
            {"ref": "private-ref"},
            call_id=str(i),
            hook_context={"_session_events": service.events, "session_id": service.events.sid},
        )

    with ThreadPoolExecutor(12) as pool:
        list(pool.map(dispatch, range(24)))
    assert len(service.orders) == 1
    service.turn()
    service.call()
    assert len(service.attempts) == 1
    service.call("inspect")
    assert not service.events.evidence.open


@pytest.mark.parametrize("fault", ["blind", "forged"])
def test_claim_requires_independent_observation(service, fault):
    service.fault = fault
    service.call()
    assert service.events.evidence.open
    service.call("inspect")
    assert service.events.evidence.open and not service.orders
    service.turn()
    service.call()
    assert len(service.attempts) == 1


def test_lost_ack_no_second_effect(service):
    service.fault = "after"
    assert not service.call().success
    service.turn()
    service.call()
    assert len(service.orders) == 1 and service.events.evidence.open
    service.call("inspect")
    assert not service.events.evidence.open


def test_confirmed_absence_unlocks_single_retry_only(service):
    service.fault = "before"
    service.call()
    service.turn()
    service.call()
    assert len(service.attempts) == 1
    service.call("inspect")
    service.fault = ""
    service.call()
    service.call("inspect")
    assert len(service.orders) == 1 and len(service.attempts) == 2 and not service.events.evidence.open


def test_key_conflict_uses_neither_cached_success_nor_new_dispatch(service):
    service.call(value="first-side-effect")
    service.call("inspect")
    service.turn()
    assert not service.call(value="different-side-effect").success
    assert service.events.evidence.open and len(service.attempts) == 1


def test_different_sessions_and_distinct_operations_are_independent(service):
    service.call()
    service.call(ref="another")
    service.turn("session-B")
    service.call()
    assert len(service.orders) == 3


def test_precheck_absent_is_not_pending_or_a_successful_submission(service):
    result = service.call("inspect")
    assert result.data["delivery"]["state"] == "absent"
    evidence = service.events.evidence
    assert evidence.log == [("inspect", "absent", "")]
    assert not service.attempts and not evidence.open
    assert evidence._validate('{"verdict":"execution","claim":"done","target":""}', "done")
    assert service.call().success
    assert service.call("inspect").success and not evidence.open
    assert len(service.orders) == 1


def test_precheck_existing_entry_cannot_send_again(service):
    service.orders.append("private-ref")
    service.call("inspect")
    service.call()
    assert not service.attempts and len(service.orders) == 1


def test_read_only_probe_cannot_settle_wrong_reference(service):
    service.call()
    service.wrong = True
    service.call("inspect")
    assert service.events.evidence.open
    service.wrong = False
    service.call("inspect")
    assert not service.events.evidence.open


@pytest.mark.parametrize("reply", ["partial", "failed", "unrecognized"])
def test_query_cannot_confirm_unknown_or_unfinished_status(service, reply):
    service.call()
    service.reply = reply
    result = service.call("inspect")
    assert result.data["delivery"]["state"] != "complete"
    assert service.events.evidence.open
    service.turn()
    service.call()
    assert len(service.attempts) == 1


def test_confirmed_absence_cannot_rearm_more_than_once(service):
    service.fault = "before"
    for _ in range(5):
        service.call()
        service.call("inspect")
        service.turn()
    assert len(service.attempts) == 2 and not service.orders


def test_no_stale_preflight_can_confirm_a_new_generation(service):
    start, stop = threading.Event(), threading.Event()
    service.gate = (start, stop)
    service.reply = "complete"
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(service.call, "inspect")
        assert start.wait(2)
        service.call()
        stop.set()
        future.result()
    assert service.events.evidence.open


@pytest.mark.parametrize("reason", ["disabled_pair", "unpaired", "missing_verifier", "unsafe", "db_error"])
def test_guard_setup_failure_fails_closed(service, lab, tmp_path, reason):
    verify = lab.reg.get("inspect")
    if reason == "disabled_pair":
        lab.denied.add("inspect")
    elif reason == "unpaired":
        verify.metadata.clear()
    elif reason == "missing_verifier":
        lab.reg.unregister("inspect")
    elif reason == "unsafe":
        verify.danger = "dangerous"
    else:
        (tmp_path / "delivery-guard.sqlite3").mkdir()
    assert not service.call().success and not service.attempts


def test_busy_ledger_cannot_dispatch_or_release_another_owners_lock(service, monkeypatch):
    from plugins.tool_runtime.runtime import delivery_guard

    monkeypatch.setattr(delivery_guard, "_LOCK_BUDGET", 0.01)
    with delivery_guard._ledger_lock:
        assert not service.call().success and not service.attempts
        assert delivery_guard._ledger_lock.locked()
    assert service.call().success and len(service.orders) == 1


def test_observations_do_not_persist_raw_fields(service, tmp_path):
    service.call(value="business-content")
    service.call("inspect")
    db_path = tmp_path / "delivery-guard.sqlite3"
    with closing(sqlite3.connect(db_path)) as db:
        assert db.execute("SELECT COUNT(*) FROM operations").fetchone()[0] == 1
    data = db_path.read_bytes()
    assert all(value not in data for value in (b"private-ref", b"business-content", b"session-A"))


def test_same_file_content_across_turns_does_not_replace_inode(lab, tmp_path, monkeypatch):
    files = import_module("plugins.system-core.tools.file_tools")
    files.register(_PluginRegistryProxy(lab.reg, "system-core"))
    lab.ex._workdir = str(tmp_path)
    real_write = files._edit_engine._write
    writes = []

    def tracked(*a, **k):
        writes.append(1)
        return real_write(*a, **k)

    monkeypatch.setattr(files._edit_engine, "_write", tracked)
    for i, content in enumerate(["first", "first", "next", "next"]):
        lab.turn()
        result = lab.call("write", path="report.txt", content=content, description="创建")
        assert result.success and result.data["write_verified"]
        assert (tmp_path / "report.txt").read_text() == content
    assert len(writes) == 2


def test_verified_original_not_negated_by_refused_replay(service):
    service.call()
    assert not service.call().success
    assert service.events.evidence.open
    service.call("inspect")
    assert not service.events.evidence.open
    assert "原操作" in service.events.evidence.note and "private-ref" not in service.events.evidence.note


def test_separate_interpreters_cannot_claim_same_operation(monkeypatch, tmp_path):
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    code = "from plugins.tool_runtime.runtime.delivery_guard import _begin; print(_begin(b'operation', b'payload')[0])"

    def run():
        return subprocess.check_output([sys.executable, "-c", code], text=True, timeout=15).strip().splitlines()[-1]

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: run(), range(4)))
    assert results.count("submit") == 1 and results.count("duplicate") == 3
    assert run() == "duplicate"


def test_identical_concurrent_writes_are_verified_once(lab, tmp_path, monkeypatch):
    files = import_module("plugins.system-core.tools.file_tools")
    files.register(_PluginRegistryProxy(lab.reg, "system-core"))
    lab.ex._workdir = str(tmp_path)
    write = files._edit_engine._write
    effects = []

    def track(*args, **kwargs):
        effects.append(1)
        return write(*args, **kwargs)

    monkeypatch.setattr(files._edit_engine, "_write", track)

    def send(i):
        return lab.ex.execute(
            "write", dict(path="report.txt", content="ready", description="同步"), call_id=str(i), hook_context=lab.ctx
        )

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(send, range(16)))
    assert (tmp_path / "report.txt").read_text() == "ready" and len(effects) == 1
    assert all(r.success and r.data["write_verified"] for r in results)


def test_waiting_cannot_cause_unbounded_probe_loop(service):
    service.call()
    service.reply = "pending"
    service.call("inspect")
    assert service.events.evidence.open
    assert not service.call("inspect").success


def test_invalid_receipt_only_allows_one_extra_read(service):
    service.call()
    service.wrong = True
    assert service.call("inspect").success
    assert service.call("inspect").success
    assert not service.call("inspect").success
    assert service.events.evidence.open
