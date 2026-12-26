"""交付依据来自实际执行与本轮业务回执。无需联网。"""

import json
import shlex
import sys
from importlib import import_module
from itertools import product
from types import SimpleNamespace

import pytest

from app.core.services import tool_selection
from app.core.services.capability_delivery import bind_review
from app.core.services.delivery_evidence import TurnEvidence, delivery_state
from app.core.tools.explicit_reads import verified_readback
from app.plugins import sdk
from app.plugins.loaders.plugin_tool_loader import _PluginRegistryProxy
from app.tools.registry import ToolRegistry
from tests.core.test_capability_automatic import direct as direct
from tests.core.test_capability_delivery import run as run
from tests.core.test_capability_hint import _worker
from tests.core.test_capability_learning import lab as lab
from tools.eol_guard import write_text_keep_eol as write


@pytest.fixture
def host(lab):
    import_module("plugins.system-core.tools.file_tools").register(_PluginRegistryProxy(lab.reg, "system-core"))
    worker, events = _worker(lab, "把 a.txt 和 b.txt 都处理好")
    worker.session_id = events.sid
    worker.llm_config = {"模型名称": "local"}
    worker._is_cancelled = False
    worker._lifetime_expired = worker._has_pending_interject = lambda: False
    bind_review(events, worker)
    events.selection = tool_selection.SelectionAgent("turn", events.sid, "", "auto", worker.llm_config)
    return worker, events, events.evidence


def record(evidence, name, data, *, source="plugin:test", args=None, success=True, call="cid", workdir="/workspace"):
    entry = SimpleNamespace(source=source, name=name)
    evidence.capture(call, entry, args or {}, sdk.ToolResult(success, data=data), workdir)
    evidence.observe([dict(name=name, tool_call_id=call, success=success, arguments=args or {})])


def job(state, key="sensitive-job"):
    return {"delivery": {"id": key, "state": state}, "private": "do-not-export"}


def test_ticket_completion_bound_to_provider_id_and_call(host):
    _, _, state = host
    record(state, "submit", job("pending"))
    assert state.blocked("plugin:test", "submit", {})
    record(state, "query", job("pending"))
    assert "停止轮询" in state.note
    assert state.blocked("plugin:test", "query", {})
    record(state, "lookup", job("complete", "other"))
    record(state, "lookup", job("complete"), source="plugin:other")
    record(state, "lookup", job("complete"), success=False)
    state.capture(
        "x", SimpleNamespace(name="query", source="plugin:test"), {}, sdk.ToolResult(True, data=job("complete")), ""
    )
    state.observe([dict(tool_call_id="wrong", name="query", success=True)])
    assert state.open
    assert all(v not in str(vars(state)) for v in ("sensitive-job", "do-not-export"))
    record(state, "query", job("complete"))
    assert not state.open and not state.note


@pytest.mark.parametrize("value", [True, None, {}, {"id": "", "state": "complete"}, {"id": "a", "state": []}])
def test_bad_delivery_can_never_clear_a_valid_failure(host, value):
    _, _, state = host
    record(state, "submit", job("failed"))
    record(state, "query", {"delivery": value})
    assert len(state.open) == 2 and "业务验收失败" in state.note
    assert not delivery_state({"success": True, "status": "done"})


@pytest.mark.parametrize("status", ["failed", "empty", "unknown"])
def test_exit_zero_and_unrelated_success_do_not_prove_tests(host, status):
    _, _, state = host
    cmd: dict = dict(source="plugin:system-core", args={"command": "pytest -q a.py"})
    passed = {"exit_code": 0, "test_summary": "passed"}
    record(state, "bash", dict(passed, test_summary=status), **cmd)
    record(state, "bash", passed, source="plugin:system-core", args={"command": "pytest -q b.py"})
    record(state, "bash", dict(passed, exit_code=1), **cmd)
    assert state.open
    record(state, "bash", passed, **cmd)
    assert not state.open


def test_partial_children_and_failed_write_are_independent(host):
    _, _, state = host
    record(state, "programmatic", {"child_failures": 1}, source="plugin:system-ptc")
    args = {"path": "a.txt", "content": "secret", "description": "one"}
    core = "plugin:system-core"
    record(state, "write", {"write_verified": False}, source=core, args=args)
    assert state.blocked(core, "write", dict(args, path="./a.txt", description="two"))
    assert not state.blocked(core, "write", dict(args, content="new"))
    record(state, "write", {"write_verified": True}, source=core, args={"path": "b.txt"})
    assert len(state.open) == 2
    record(state, "edit", {"write_verified": True}, source=core, args={"path": "a.txt"})
    assert len(state.open) == 1 and "部分" in state.summary()
    assert "secret" not in repr(vars(state))


def test_real_executed_failure_does_not_replace_other_results_or_replay(lab, run):
    calls = []

    def queue():
        calls.append(1)
        return sdk.ToolResult(True, "受理", data=job("pending"))

    lab.add("queue", "送入队列", queue)
    result = run([("queue", {}), ("queue", {}), "已保存文件，归档还要等。"], "整理一下")
    assert len(calls) == 1 and "已保存文件" in result.answer and "尚未取得" in result.answer
    assert "sensitive-job" not in str(result.requests) + result.saved


def test_declared_text_match_cannot_reward_failed_business_result(lab):
    lab.add("package", "提交包裹", lambda: sdk.ToolResult(True, "accepted", data=job("failed")))
    lab.search("提交包裹", checks=["contains:accepted"])
    assert lab.call("package").success
    sample = lab.latest_sample()
    assert sample["ok"] and sample["check"] == "no_evidence" and not sample.get("complete")
    assert "sensitive-job" not in str(sample)


def test_user_change_clears_receipts_and_repair(host):
    worker, events, state = host
    record(state, "submit", job("pending"))
    state.repair = "old"
    worker.session_messages.append({"role": "user", "_turn_id": "next", "content": "还有呢"})
    bind_review(events, worker)
    assert not events.evidence.open and not events.evidence.repair and not events.evidence.note
    events.emit("abort")
    assert events.evidence is None


def verdict(kind, claim="green", target=""):
    return json.dumps(dict(verdict=kind, claim=claim, target=target))


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "not-json",
        "[]",
        '{"verdict":"ok","tools":["write"]}',
        verdict("write", target="other.txt"),
        verdict("read", claim="not here"),
        verdict("execute"),
    ],
)
def test_arbitrary_model_output_cannot_erase_summary_or_trigger_dispatch(host, monkeypatch, bad):
    worker, events, state = host
    monkeypatch.setattr(tool_selection, "_bounded_call", lambda *a, **k: bad)
    assert state.check(events, worker, "green") == "green"
    assert not events.steering


def test_verified_write_cannot_be_vetoed_by_suggestion_or_audit(host, monkeypatch):
    worker, events, state = host
    record(state, "write", {"write_verified": True}, source="plugin:system-core", args={"path": "a.txt"})
    monkeypatch.setattr(tool_selection, "_bounded_call", lambda *a, **kw: verdict("write", target="a.txt"))
    assert state.check(events, worker, "green") == "green"
    assert not events.steering


def test_identical_rejected_claim_cannot_pass_no_result_or_ids_sent_to_audit(host, monkeypatch):
    worker, events, state = host
    record(state, "submit", job("failed"), args={"token": "private-key"})

    def check(config, sid, messages, stopped, deadline, **kw):
        assert not stopped() and config == worker.llm_config
        assert all(word not in str(messages) for word in ("sensitive-job", "private-key", "do-not-export"))
        return verdict("receipt")

    monkeypatch.setattr(tool_selection, "_bounded_call", check)
    assert state.check(events, worker, "green") is None
    assert "业务验收失败" in state.check(events, worker, "green")
    assert state.audits == 1 and len(events.steering) == 1 and "green" not in str(events.steering)


def test_unavailable_audit_preserves_summary_and_adds_concrete_gap(host, monkeypatch):
    worker, events, state = host
    record(state, "submit", job("failed"))
    monkeypatch.setattr(tool_selection, "_bounded_call", lambda *a, **k: "")
    answer = state.check(events, worker, "部分产物已经保存。")
    assert "业务验收失败" in answer and "部分产物已经保存" in answer and not events.steering


def test_disabled_and_cross_provider_no_audit(host, lab, monkeypatch):
    worker, events, state = host
    monkeypatch.setattr(tool_selection, "_bounded_call", lambda *a, **kw: pytest.fail("unexpected request"))
    events.selection.config = {"模型名称": "other"}
    assert state.check(events, worker, "green") == "green"
    lab.setting.value = False
    events.selection.config = worker.llm_config
    assert state.check(events, worker, "green") == "green"


def test_readback_only_after_last_write_one_small_file(host, lab, tmp_path):
    worker, events, state = host
    worker._session_events = events
    worker.tools = lab.reg.schemas()
    lab.ex._workdir = str(tmp_path)
    write(tmp_path / "a.txt", "123")
    for name in ("read", "write"):
        record(state, name, {"write_verified": True}, source="plugin:system-core", args={"path": "a.txt"})
    assert state._validate(verdict("read", target="a.txt"), "green")
    assert state.readback == "a.txt"
    call = dict(id="1", function=dict(name="read", arguments='{"path":"a.txt"}'))
    worker._current_tool_calls = {"0": call}
    assert not verified_readback(worker, state.readback)  # 目录不一致
    record(
        state,
        "write",
        {"write_verified": True},
        source="plugin:system-core",
        args={"path": "a.txt"},
        workdir=str(tmp_path.resolve()),
    )
    batch = verified_readback(worker, state.readback)
    assert batch and batch.entry is ToolRegistry.get_instance().get("read")
    assert not verified_readback(worker, "b.txt")
    worker._current_tool_calls["1"] = call
    assert not verified_readback(worker, "a.txt")
    worker._current_tool_calls.pop("1")
    write(tmp_path / "a.txt", "x" * 4097)
    assert not verified_readback(worker, "a.txt")
    write(tmp_path / "a.txt", "x")
    lab.denied.add("read")
    assert not verified_readback(worker, "a.txt")


def test_late_model_result_has_no_effect_when_interrupted(host, monkeypatch):
    worker, events, state = host

    def late(*args, **kw):
        worker._has_pending_interject = lambda: True
        return verdict("execution")

    monkeypatch.setattr(tool_selection, "_bounded_call", late)
    assert state.check(events, worker, "green") == "green" and not events.steering


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")
def test_real_exit_zero_cannot_hide_a_failed_test_with_learning_off(direct, tmp_path):
    direct.setting.value = False
    direct.start("核实这个项目的现状")
    write(tmp_path / "test_delivery.py", "def test_delivery():\n    assert 0 == 1\n")
    cmd = f"{shlex.quote(sys.executable)} -I -m pytest -q test_delivery.py || true"
    result = direct.invoke("bash", command=cmd, description="核实项目")
    assert result.success and result.data["exit_code"] == 0 and result.data["test_summary"] == "failed"
    state = direct.events.evidence
    state.observe([dict(name="bash", tool_call_id="private-call-1", success=True)])
    assert state.open and "验收失败" in state.note


def test_audit_shares_search_budget(host, monkeypatch):
    worker, events, state = host
    events.selection.requests = 3
    monkeypatch.setattr(tool_selection, "_bounded_call", lambda *a, **k: pytest.fail("over budget"))
    assert state.check(events, worker, "green") == "green"
    assert events.selection.requests == 3 and not state.audits


def test_hidden_discovery_and_opaque_alternatives(host):
    _, _, state = host
    record(state, "tool_search", None, source="plugin:assistant_hub")
    assert not state.log
    record(state, "bash", {"exit_code": 0}, source="plugin:system-core")
    assert state._validate(verdict("write", target="a.txt"), "green") is None


@pytest.mark.parametrize(
    "command, expected",
    [
        ('"venv/my folder/python3.14" -I -m pytest || true', True),
        (r"C:\Python\python.exe -B -X dev -m unittest", True),
        ("CI=1 uv run python -m pytest", True),
        ("poetry run pytest||true", True),
        ("python -c 'print(1)' -m pytest", False),
        ("python test.py -m pytest", False),
        ("echo pytest", False),
        ("python -W -m pytest", False),
        ("python -m 'pytest", False),
    ],
)
def test_command_entry_is_not_a_text_search(command, expected):
    from app.core.services.capability_acceptance import is_test_command

    assert is_test_command(command) is expected


def test_real_worker_correction_cannot_authorize_tool_calls(lab, run, monkeypatch):
    def audit(self, events, worker, draft):
        return self._validate(verdict("execution"), draft)

    monkeypatch.setattr(TurnEvidence, "_audit", audit)
    result = run(["green", ("vendor_z81", {})])
    assert not lab.calls and len(result.requests) == 2 and "green" not in result.saved
    assert "没有成功执行" in result.answer


def test_audit_timeout_never_replaces_normal_summary(host, monkeypatch):
    worker, events, state = host
    record(state, "write", {"write_verified": True}, source="plugin:system-core", args={"path": "a.txt"})
    monkeypatch.setattr(tool_selection, "_bounded_call", lambda *a, **k: "")
    summary = "a.txt 的版本号是 1.0.0，其他内容保持不变。"
    assert state.check(events, worker, summary) == summary
    assert not events.steering


def test_unresolved_ticket_survives_incomplete_ledger(host, monkeypatch):
    worker, events, state = host
    record(state, "send", job("pending"))
    for _ in range(80):
        record(state, "other", None)
    monkeypatch.setattr(tool_selection, "_bounded_call", lambda *a, **k: pytest.fail("incomplete ledger"))
    answer = state.check(events, worker, "部分产物已经保存。")
    assert len(state.log) == 64 and "尚未取得" in answer and "部分产物已经保存" in answer


def test_no_extra_check_on_opaque_success_without_counterevidence(host, monkeypatch):
    worker, events, state = host
    record(state, "alternate", job("complete"))
    monkeypatch.setattr(tool_selection, "_bounded_call", lambda *a, **k: pytest.fail("no actionable check"))
    assert not state.needs_check(events, worker)
    assert state.check(events, worker, "green") == "green"


def test_restricted_and_child_sessions_do_not_hold_receipts(host):
    worker, events, state = host
    record(state, "send", job("failed"))
    events.allowed_tools = {"read"}
    bind_review(events, worker)
    assert events.evidence is None
    events.allowed_tools = None
    events.child = True
    bind_review(events, worker)
    assert events.evidence is None


def test_three_step_receipt_matrix(lab):
    # 交叉两种同名回执、同源异 ID、四种业务状态和调用本身的成败。
    targets = [("plugin:A", "k1"), ("plugin:B", "k1"), ("plugin:A", "k2")]
    cases = list(product(targets, ["pending", "failed", "partial", "complete"], [True, False]))
    for operations in product(cases, repeat=3):
        state = TurnEvidence("核对归档和发布")
        pending = set()
        for i, (target, status, ok) in enumerate(operations):
            source, key = target
            record(state, "submit" if i == 0 else "check", job(status, key), source=source, success=ok, call=str(i))
            if status != "complete":
                pending.add(target)
            elif ok:
                pending.discard(target)
            assert len(state.open) == len(pending)
            assert bool(state.summary()) == bool(pending)


def test_model_repeating_an_unsettled_request_cannot_spin_forever(lab, run):
    submits = []

    def queue():
        submits.append(1)
        return sdk.ToolResult(True, "accepted", data=job("pending"))

    lab.add("queue", "送入队列", queue)
    result = run([("queue", {})] * 8 + ["green"], "打个包")
    assert submits == [1]
    assert len(result.requests) <= 4 and "尚未取得" in result.answer


def test_any_useful_batch_resets_repeat_limit(host):
    _, _, state = host
    record(state, "submit", job("pending"))
    for i in range(3):
        cid = str(i)
        assert state.blocked("plugin:test", "submit", {}, cid)
        state.observe([dict(tool_call_id=cid, name="submit", success=False)])
        assert not state.repair
        record(state, "check", job("complete", "other"))
    assert state.open and not state.repair


@pytest.mark.parametrize("reply,checks", [("r12", 1), ("R12", 2), ("r12!", 2), ("z9", 2)])
def test_short_failure_reply_needs_independent_agreement(host, monkeypatch, reply, checks):
    worker, events, state = host
    state.task = "请运行全部测试。通过只答 q34，未通过只答 r12。"

    def query(*args, **kwargs):
        if state.audits == 1:
            return json.dumps(dict(verdict="execution", claim="q34", target="", failure="r12"))
        return '{"verdict":"ok"}'

    monkeypatch.setattr(tool_selection, "_bounded_call", query)
    assert state.check(events, worker, "q34") is None
    assert "r12" not in str(events.steering)
    assert state.check(events, worker, reply) == reply
    assert state.audits == checks
