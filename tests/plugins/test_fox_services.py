"""通过真实的能力池和 AgentEngine 验证可选服务、权限、子任务和换代。"""

import importlib
import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from drifox_zero import sdk
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.loaders import service_loader
from fox_runtime.adaptive import AdaptiveAudit, DelegatedLease
from fox_runtime.observations import SECTIONS, RuntimeViews
from tests.plugins.fox_session_probe import make_turn, run_session
from plugins.runtime_bridge.execution.delegation import SubAgentExecutor
from plugins.runtime_service.registries import agent_runtime_registry as runtimes

PREFIX = "service.fox-runtime:"
NAME = "fox-runtime"
PATH = Path(__file__).resolve().parents[2] / "plugins" / NAME


@pytest.fixture
def services(monkeypatch):
    runtimes.runtime_options()
    driver = runtimes.AgentRuntimeRegistry.get_instance().drivers()[NAME]
    manifest = json.loads((PATH / ".drifox-plugin/plugin.json").read_bytes())
    plugin = NS(name=NAME, path=PATH, manifest=manifest)
    registry = CapabilityRegistry()
    declared = {PREFIX + name for name in (*SECTIONS, "describe", "subscribe", "receipts", "totals", "turn")}
    pool = registry.build_pool(plugin="probe", host=None, surface="default", declared=declared)
    assert PREFIX + "summary" not in pool

    def load():
        service_loader._load(registry, plugin, standalone=True)

    def unload():
        service_loader._unload(registry, NAME)

    try:
        load()
        monkeypatch.setitem(
            driver.create_session.__init__.__globals__, "caps_for", lambda cap, **_: pool[cap] if cap in pool else None
        )
        yield driver, pool, load, unload, registry
    finally:
        registry.clear()


def test_service_lifecycle_reload_and_manifest(services):
    driver, pool, load, unload, registry = services
    restricted = registry.build_pool(plugin="other", host=None, surface="default", declared={PREFIX + "summary"})
    assert PREFIX + "hooks" not in restricted and PREFIX + "summary" in restricted
    desc = pool[PREFIX + "describe"]()
    assert len(desc["native_hooks"]) == 16 and len(desc["bound_hooks"]) == 14
    assert "session_start" not in desc["bound_hooks"]
    sid = "private-session"
    run_session(driver, make_turn(temporary=True))
    assert pool[PREFIX + "summary"](sid) is None
    run_session(driver, make_turn())
    assert restricted[PREFIX + "summary"](sid)["status"] == "completed"
    assert pool[PREFIX + "summary"]("elsewhere") is None
    old = pool[PREFIX + "summary"]
    load()
    assert pool[PREFIX + "describe"]()["generation"] != desc["generation"]
    assert pool[PREFIX + "summary"](sid) is None
    run_session(driver, make_turn())
    assert pool[PREFIX + "summary"](sid)["steps"] == 1
    unload()
    assert PREFIX + "summary" not in pool
    with pytest.raises(PermissionError):
        old(sid)
    run_session(driver, make_turn())


@pytest.mark.parametrize(("completion", "output", "estimated"), [(91, 91, False), (0, 2, True)])
def test_fox_uses_measured_prompt_and_only_estimates_missing_output(services, completion, output, estimated):
    driver, pool, *_ = services
    turn = make_turn("measured", infer=lambda: {"prompt_tokens": 1234, "completion_tokens": completion})
    run_session(driver, turn)
    context = pool[PREFIX + "context"]("measured")
    assert context["last_request_tokens"] == context["measured_input_tokens"] == 1234
    assert context["output_tokens"] == output
    assert context.get("output_is_estimate", False) is estimated


def test_scoped_events_are_consumable_without_grant_or_content(services):
    driver, pool, *_ = services
    sid, task, agent = "private-session", "secret-task", "secret-role"
    grant = driver.delegate(sid, task, agent, {"secret-tool"})

    def infer():
        assert pool[PREFIX + "summary"](sid, task_id=task)["status"] == "running"
        assert grant.begin(grant.identity, "secret-call", "secret-tool", "secret-target")
        assert grant.approve(grant.identity, "secret-call", "secret-tool", "secret-target", "secret-target")
        assert not grant.approve(grant.identity, "secret-call", "secret-tool", "secret-target", "secret-target")
        grant.audit.usage({"completion_tokens": 15, "elapsed_ms": 1300, "ttft_ms": 300})
        grant.audit.result("secret-call", "secret-tool", True, "secret-content", [], [])
        grant.audit.project("send", [], [("tool", "secret-call", "secret-content", 21)], [], policy="private")
        grant.audit.answer("secret-answer")
        return {}

    run_session(driver, make_turn(task=task, infer=infer), grant)
    rows = {key: pool[PREFIX + key](sid, task_id=task) for key in SECTIONS}
    assert "secret" not in json.dumps(rows) and "private" not in json.dumps(rows)
    assert rows["permissions"]["consumed"] == rows["permissions"]["approved"] == 1
    assert rows["context"]["estimated_request_tokens"] == 21
    assert rows["context"]["results_at_send"] == 1
    # 新请求前已有 15 个实测 Token，测试模型返回的 "answer" 缺少用量，单独估算 2 个。
    assert rows["context"]["prior_output_tokens"] == 15
    assert rows["context"]["output_tokens"] == 17
    assert rows["context"]["output_is_estimate"] is True
    assert rows["context"]["timed_tokens"] == 15
    assert rows["context"]["generation_ms"] == 1000
    assert rows["context"]["ttft_ms"] == 300
    assert rows["evidence"]["edges"] == 2
    assert pool[PREFIX + "summary"](sid) is None
    events = rows["hooks"]["events"]
    names = [e["event"] for e in events]
    assert names == [
        "delegation_start",
        "run_start",
        "before_model",
        "approval_requested",
        "approval_resolved",
        "before_tool",
        "after_tool",
        "before_context",
        "after_context",
        "after_model",
        "run_end",
        "delegation_end",
    ]
    read = pool[PREFIX + "hooks"]
    events[0]["event"] = "mutated"
    assert read(sid, task_id=task)["events"][0]["event"] == "delegation_start"
    assert not read(sid, task_id=task, after=events[-1]["seq"])["events"]
    run_session(driver, make_turn(task=task), grant)
    prior = rows["lineage"]["run_id"]
    assert read(sid, task_id=task, after=999, run_id=prior)["reset"]
    assert pool[PREFIX + "lineage"](sid, task_id=task)["parent_run_id"] == prior
    grant.close()
    with pytest.raises(RuntimeError, match="delegation"):
        run_session(driver, make_turn(task=task), grant)


def test_hook_subscription_is_optional_and_disposed(services, monkeypatch):
    driver, pool, load, *_ = services
    ticks = []

    def timer(fn, interval, *, repeat):
        assert interval > 0 and repeat
        ticks.append(fn)
        return Mock()

    monkeypatch.setitem(vars(sdk), "MainTimer", timer)
    received = []
    subscribe = pool[PREFIX + "subscribe"]
    disconnect = subscribe("s", received.append)
    subscribe("s", lambda _: 1 / 0)
    run_session(driver, make_turn("s"))
    assert not received
    ticks[0]()
    ticks[0]()
    assert len(received) == 1 and received[0]["events"][-1]["event"] == "run_end"
    run_session(driver, make_turn("s"))
    ticks[0]()
    assert len(received) == 2 and received[-1]["reset"]
    disconnect()
    disconnect()
    run_session(driver, make_turn("s"))
    ticks[0]()
    assert len(received) == 2
    subscribe("s", received.append)
    load()
    ticks[0]()
    assert len(received) == 2


def test_remote_hook_subscriptions_reclaim_idle_leases_and_do_not_block_worker(monkeypatch):
    import socket
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    from drifox_zero.distribution import primary_surface
    from drifox_zero.process_pool import ProcessPool

    key = PREFIX + "subscribe"
    surface = primary_surface()
    cls = importlib.import_module("plugins.fox-runtime.services").HookSubscriptions
    row = None

    def read(*args, **kwargs):
        return row

    subscriptions = cls(read)
    timer = Mock()
    monkeypatch.setitem(vars(sdk), "MainTimer", lambda *args, **kwargs: timer)
    # This is the worker owner thread of the test socketpair; no Qt event loop is required.
    monkeypatch.setitem(vars(sdk), "is_main_thread", lambda: True)
    monkeypatch.setattr(CapabilityRegistry, "resolve_declared", lambda _, owner: {key} if owner == "viewer" else set())
    left, right = socket.socketpair()

    def wait_for(predicate):
        deadline = time.monotonic() + 3
        while not predicate():
            assert time.monotonic() < deadline
            time.sleep(0.005)

    entered, release = threading.Event(), threading.Event()

    def slow_callback(_):
        entered.set()
        release.wait(3)

    with ThreadPoolExecutor(1) as loop:
        host = ProcessPool(left, registry=CapabilityRegistry(), post=loop.submit)
        worker = ProcessPool(right, worker=True, registry=CapabilityRegistry(), post=loop.submit)
        try:
            for node in (host, worker):
                node.install([(key, surface, "worker", None)], {})
                node.ready = True
                node.channel.start()
            worker.registry.register(key, lambda _: subscriptions.subscribe, surface=surface, owner="fox-runtime")
            pool = host.registry.build_pool(host=None, plugin="viewer", surface=surface)
            wait_for(lambda: key in pool)

            # Use the documented inject form. Retiring a branch may invalidate the returned
            # remote cleanup before it can be called, so lease retirement must stop the timer.
            branch = pool.branch(key)
            branch.inject([], lambda ready: ready[key]("idle", lambda _: None), optional=[key])
            assert len(subscriptions.listeners) == 1 and len(worker.leases) == 1
            branch.close()
            wait_for(lambda: not worker.leases and not subscriptions.listeners and timer.stop.call_count == 1)

            # Explicit unsubscribe remains idempotent while the capability is still live.
            another = pool.branch(key)
            stop = another[key]("explicit", lambda _: None)
            stop()
            stop()
            assert not subscriptions.listeners and timer.stop.call_count == 2
            another.close()
            wait_for(lambda: not worker.leases)

            # Delivery across the real channel is notification-only. A slow UI callback
            # cannot hold the worker owner thread or require a result before it returns.
            live = pool.branch(key)
            stop = live[key]("busy", slow_callback)
            row = {"run_id": "test", "events": [{"seq": 1}]}
            loop.submit(subscriptions.flush).result(timeout=1)
            assert entered.wait(2) and not release.is_set()
            release.set()
            stop()
            assert not subscriptions.listeners and timer.stop.call_count == 3
            live.close()
            wait_for(lambda: not worker.leases)
        finally:
            release.set()
            host.close()
            worker.close()
            subscriptions.close()


@pytest.mark.parametrize("terminal", ["run_cancelled", "run_error"])
def test_failed_and_cancelled_hook_without_exception_text(services, terminal):
    driver, pool, *_ = services

    def infer():
        if terminal == "run_error":
            raise ValueError("private-text")
        return None

    turn = make_turn(infer=infer)
    if terminal == "run_error":
        with pytest.raises(RuntimeError, match="private-text"):
            run_session(driver, turn)
    else:
        turn.cancelled = True
        run_session(driver, turn)
    row = pool[PREFIX + "hooks"](turn.session_id)
    assert [r["event"] for r in row["events"]][-1] == terminal
    assert "private-text" not in json.dumps(row)


def test_bounded_snapshot_and_independent_service_instances():
    views = RuntimeViews()
    other = RuntimeViews()
    try:
        for i in range(128):
            grant = DelegatedLease(str(i), "t", "role", {"read"})
            views.attach(grant.audit, False)
        grant = DelegatedLease("128", "t", "role", {"read"})
        views.attach(grant.audit, False)
        assert not views.reader("summary")("0")
        assert not other.reader("summary")("128")
        for _ in range(270):
            grant.audit.hook("after_model")
        row = views.reader("hooks")("128")
        assert row and row["truncated"] and len(row["events"]) == 256
        views.close()
        assert not views.reader("summary")("128")
    finally:
        views.close()
        other.close()


@pytest.mark.parametrize("runtime", ["fox-runtime", "builtin"])
def test_explicit_parent_choice_for_members_and_children(runtime, services, monkeypatch):
    _, pool, *_ = services
    session = NS(metadata={"agent_runtime": runtime}, is_temp=False)
    team = NS(get_leader_window_id=lambda run_id: "", origin_session=lambda run_id: "parent")
    backend = NS(get_current_session=lambda sid: session if sid == "parent" else None)
    assert runtimes.team_choice(team, backend, "run") == NAME
    team.get_leader_window_id = lambda run_id: "leader"
    assert runtimes.team_choice(team, backend, "run", "parent") == NAME
    assert runtimes.team_choice(team, backend, "run") == ""
    child = SubAgentExecutor("t", "role", "task", {}, None, tool_resources=NS(_backend=backend))
    child._task_session_id = "parent"
    child._runtime_grant = child._delegate([])
    monkeypatch.setattr(child, "_serialize_for_api", lambda *a: NS(messages=[]))
    monkeypatch.setattr(child, "_make_api_call", lambda *a: ("正文", [], "思考"))
    monkeypatch.setattr(child, "_resolve_round_limit", lambda: 2)
    hook = Mock()
    monkeypatch.setattr(child, "_trigger_hook_sync", hook)
    assert child._execute_agent_loop([], [], {}) == "正文"
    assert [c.args[0] for c in hook.call_args_list] == ["PreAssistantMessage", "PostAssistantMessage", "Stop"]
    row = pool[PREFIX + "summary"]("parent", task_id="t")
    assert row
    if row:
        assert row["steps"] == 1
        assert isinstance(child._runtime_grant, DelegatedLease)
        child._runtime_grant.close()


def test_denial_cannot_be_upgraded_to_lease():
    grant = DelegatedLease("s", "t", "role", {"read"})
    with pytest.raises(PermissionError):
        grant.bind("s", "other")
    assert grant.begin(grant.identity, "call", "read", "target")
    grant.deny("call", "read", "target")
    assert not grant.approve(grant.identity, "call", "read", "target", "target")


def test_consumer_hints_disappear_when_service_is_revoked(services, monkeypatch, optional_trace_ui):
    driver, pool, _, unload, _ = services
    if optional_trace_ui:
        _fox_status = importlib.import_module("agent-trace.ui.trace_card")._fox_status

    team = importlib.import_module("plugins.system-team.ui.drawer")
    subagent = importlib.import_module("plugins.system-subagent.ui.session_card")
    monkeypatch.setitem(vars(sdk), "pool_for", lambda **kw: pool)
    run_session(driver, make_turn("s"))
    grant = driver.delegate("s", "task", "role", set())
    run_session(driver, make_turn("s", task="task"), grant)
    if optional_trace_ui:
        assert "Fox" in _fox_status("s")
    # Team members now consume the scoped presentation DTO rather than the
    # retired private UI permission reader. Runtime-specific details must not
    # be copied into that DTO, even when the optional service is available.
    raw_team = {"run_id": "r", "runs": {"r": {"members": [
        {"window_id": "s", "agent_name": "leader", "capability": {"private": "Fox"}},
    ], "leader": "s", "states": {"s": "idle"}}}}
    visible_team = team._presentation.project(raw_team, "s")
    assert visible_team["runs"]["r"]["members"][0]["window_id"] == "s"
    assert "Fox" not in json.dumps(visible_team)
    assert not team._presentation.project(raw_team, "other")["runs"]
    assert "delegation_end" in subagent._runtime_hint("s", "task")
    assert not subagent._runtime_hint("other", "task")
    unload()
    if optional_trace_ui:
        assert not _fox_status("s")
    assert PREFIX + "hooks" not in pool
    assert team._presentation.project(raw_team, "s") == visible_team
    assert not subagent._runtime_hint("s", "task")


def test_host_denial_never_enters_tool_execution(services, monkeypatch, tmp_path):
    driver, pool, *_ = services
    session = NS(metadata={"agent_runtime": NAME}, is_temp=False)
    executor = NS(
        _backend=NS(get_current_session=lambda sid: session),
        runtime_target=lambda sid, name: ("role", str(tmp_path), name),
        execute=Mock(),
    )
    child = SubAgentExecutor("task", "role", "work", {}, None, tool_resources=executor)
    child._task_session_id = "s"
    child._runtime_grant = child._delegate([{"function": {"name": "read"}}])
    monkeypatch.setattr(child, "_check_ui_tool_permission", lambda *a: "deny")
    monkeypatch.setattr(child, "_serialize_for_api", lambda *a: NS(messages=[]))
    calls = iter(
        [("", [dict(id="r", function=dict(name="read", arguments={"path": "private.py"}))], ""), ("已拒绝", [], "")]
    )
    monkeypatch.setattr(child, "_make_api_call", lambda *a: next(calls))
    monkeypatch.setattr(child, "_trigger_hook_sync", Mock())
    monkeypatch.setattr(child, "_resolve_round_limit", lambda: 3)
    assert child._execute_agent_loop([], [{"function": {"name": "read"}}], {}) == "已拒绝"
    executor.execute.assert_not_called()
    row = pool[PREFIX + "permissions"]("s", task_id="task")
    assert row["requested"] == row["denied"] == 1
    assert row["approved"] == row["consumed"] == 0
    events = [e["event"] for e in pool[PREFIX + "hooks"]("s", task_id="task")["events"]]
    assert "approval_resolved" in events and "before_tool" not in events and "after_tool" not in events


def test_strategy_and_evidence_show_only_counters(services):
    driver, pool, *_ = services

    def infer():
        assert isinstance(turn.audit, AdaptiveAudit)
        turn.audit.plan("private-profile", ["private-file"], set(), False)
        turn.audit.reused("secret")
        turn.audit.project("send", [], [], [], policy="private-policy")
        turn.audit.observe("secret", "write", "secret", "secret", True, True, "")
        turn.audit.assess(True, True)
        return {}

    turn = make_turn("s", infer=infer)
    run_session(driver, turn)
    strategy = pool[PREFIX + "strategy"]("s")
    evidence = pool[PREFIX + "evidence"]("s")
    assert strategy["reused"] == 1 and strategy["accelerated"]
    assert evidence["verified"] == 1
    assert all(value not in json.dumps([strategy, evidence]) for value in ("private", "secret"))


def test_receipts_and_totals_are_scoped_and_reset(services):
    driver, pool, load, unload, _ = services
    receipts = pool[PREFIX + "receipts"]
    totals = pool[PREFIX + "totals"]

    def infer():
        assert isinstance(turn.audit, AdaptiveAudit)
        assert totals()["runs"] == 0
        for cid, kind, ok in [("c1", "write", True), ("c2", "write", False), ("test", "test", True)]:
            turn.audit.observe(cid, kind, "private", "private", True, ok, "")
        turn.audit.reused("c1")
        turn.audit.project("send", [], [("user", "", "private", 13)], [], policy="private")
        turn.audit.project("send", [], [("user", "", "private", 21)], [], policy="private")
        return {}

    turn = make_turn("s", infer=infer)
    run_session(driver, turn)
    assert receipts("s", ["c1", "c2", "test", "c1", "unknown"]) == {"matched": 2, "verified": 1}
    assert receipts("s", ["c2"]) == {"matched": 1, "verified": 0}
    assert receipts("s", ["test"]) is None
    assert receipts("other", ["c1"]) is None
    assert receipts("s", ["c1"] * 513) is None
    assert receipts("s", "c1") is None
    assert receipts("s", [None]) is None
    assert totals()["reused"] == 1
    assert totals()["sends"] == 2
    assert pool[PREFIX + "context"]("s")["last_request_tokens"] == 21
    assert pool[PREFIX + "context"]("s")["estimated_request_tokens"] == 34
    run_session(driver, make_turn("s", temporary=True))
    grant = driver.delegate("s", "task", "role", set())
    run_session(driver, make_turn("s", task="task"), grant)
    assert totals()["runs"] == totals()["completed"] == 1
    run_session(driver, make_turn("s"))
    assert not receipts("s", ["c1"])
    assert totals()["runs"] == 2
    unload()
    load()
    assert pool[PREFIX + "totals"]()["runs"] == 0
    with pytest.raises(PermissionError):
        totals()


def test_runtime_consumers_use_only_declared_data(services, monkeypatch):
    driver, pool, _, unload, _ = services
    board = importlib.import_module("plugins.team-board.ui.board")
    history = importlib.import_module("plugins.history-manager.ui.history_web_page")
    inspect = importlib.import_module("plugins.system-diagnostics.tools.plugin_inspect")
    run_session(driver, make_turn("s"))

    def lookup(key, **kwargs):
        return pool[key] if key in pool else None

    monkeypatch.setattr(board, "caps_for", lookup)
    monkeypatch.setattr(history, "_api", lookup)
    assert "Fox" in board.TeamBoard._owner_runtime("s")
    assert not board.TeamBoard._owner_runtime("other")
    preview = Mock()
    page = NS(
        _view=object(),
        isVisible=lambda: True,
        _active_menu=None,
        _session_preview=preview,
        _member_lookup={},
        _preview_dirs={},
        _known_ids={"s"},
        _result=lambda ok: ok,
    )

    def role():
        history.HistoryPage.rpc_session_preview(page, {"id": "s", "role": "开发"})
        return preview.show_for_row.call_args.args[3]["role"]

    assert "开发 · 最近 Fox" in role()
    page._known_ids.clear()
    assert role() == "开发"
    caps = {
        "service.extension_host:inspect": lambda **kw: {"ok": True},
        PREFIX + "describe": lookup(PREFIX + "describe"),
        PREFIX + "totals": lookup(PREFIX + "totals"),
    }

    def detail(plugin):
        return inspect._impl({"capabilities": caps}, action="detail", plugin=plugin, include_runtime=True).data

    assert "runtime" not in detail("another")
    assert "runtime" not in inspect._impl({"capabilities": caps}, action="detail", plugin=NAME).data
    runtime = detail(NAME)["runtime"]
    assert runtime["since_load"]["completed"] == 1 and "generation" not in runtime
    monkeypatch.setitem(vars(sdk), "pool_for", lambda *args, **kwargs: pool)
    assert inspect._runtime_info(NS(declared=lambda: set())) == {}

    class ToolPool(dict):
        def declared(self):
            return {PREFIX + "totals"}

    assert inspect._runtime_info(ToolPool()) == {"since_load": runtime["since_load"]}
    unload()
    assert not board.TeamBoard._owner_runtime("s")
    assert "runtime" not in detail(NAME)


def test_turn_metrics_are_isolated_and_durable(services, tmp_path):
    from fox_runtime.governance import RunJournal, reference

    driver, pool, _, _, _ = services
    query = pool[PREFIX + "turn"]
    turn = make_turn(task="first")
    run_session(driver, turn)
    data = query(turn.session_id, "first")
    assert data["status"] == "completed" and not data["child"]
    assert query("elsewhere", "first") is None
    assert query(turn.session_id, "") is None
    assert "private-session" not in json.dumps(data)
    path = tmp_path / "runs.sqlite3"
    journal = RunJournal(path)
    try:
        # 消息标识与执行器的内部轮次标识可以不相同。
        journal.put(turn.audit.export(), metrics=(reference("card-one"), data))
    finally:
        journal.close()
    data["context"]["sends"] = -1
    assert query(turn.session_id, "first")["context"]["sends"] >= 0
    run_session(driver, make_turn(task="second"))
    assert query(turn.session_id, "first") is None
    assert query(turn.session_id, "second")["run_id"] != data["run_id"]
    assert RunJournal.read_metrics(path, turn.session_id, "card-one")["run_id"] == data["run_id"]
    assert RunJournal.read_metrics(path, turn.session_id, "second") is None
    assert RunJournal.read_metrics(path, "elsewhere", "card-one") is None
