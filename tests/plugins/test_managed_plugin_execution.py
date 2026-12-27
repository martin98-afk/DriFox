"""真实宿主能力池、试载、分支回收、任务撤销与解释器执行。"""

import gc
import threading
import weakref
from contextlib import ExitStack

import pytest
from PyQt5.QtCore import QObject, pyqtSignal

from plugins.foundation.capabilities import execution
from drifox_zero.capabilities.injection import defer_injections
from drifox_zero.capabilities.pool import CapabilityDenied
from plugins.foundation.capabilities import ui_core
from drifox_zero.capabilities.registry import CapabilityRegistry
from drifox_zero.contracts.capabilities import ManagedCapabilityPoolView
from drifox_zero.kernel import ComponentReloaderRegistry, ReloadContext

CPU = "task.compute"
BG = "task.background"
READ = "session.read"


@pytest.fixture
def reg():
    reg = CapabilityRegistry()
    for side in ("ui", "tool"):
        reg.register(CPU, ui_core._task_compute, surface=side)
        reg.register(BG, ui_core._task_background, surface=side)
        reg.register(READ, lambda _: lambda **kw: kw, surface=side)
    yield reg
    reg.clear()
    execution.release_idle()


def caps(reg, name="demo", side="tool"):
    return reg.build_pool(plugin=name, host=None, surface=side, declared={BG, CPU, READ})


def count_bytes(blob):
    return str(sum(blob)).encode()


class Emitter(QObject):
    changed = pyqtSignal(int)


def test_branch_disconnects_children_recursively_and_cannot_widen(reg):
    parent = caps(reg)
    assert isinstance(parent, ManagedCapabilityPoolView)
    child = parent.branch(BG, READ)
    leaf = child.branch(READ)
    with pytest.raises(CapabilityDenied):
        leaf.restrict(BG)
    with pytest.raises(RuntimeError):
        getattr(leaf.restrict(READ), "close")()
    events = []
    leaf.on_dispose(lambda: events.append("leaf"))
    child.on_dispose(lambda: events.append("child"))
    read = leaf[READ]
    assert len(reg.runtime_snapshot("demo")["scopes"]) == 3
    child.close()
    child.close()
    assert events == ["child", "leaf"]
    assert child.status(BG) == leaf.status(READ) == "disposed"
    with pytest.raises(CapabilityDenied):
        read()
    assert len(reg.runtime_snapshot("demo")["scopes"]) == 1
    assert parent[READ]() == {}
    reg.release_plugin("demo")
    assert events == ["child", "leaf"]


def test_window_owns_signal_and_timer_and_drops_queued_result(reg, qtbot):
    from PyQt5 import sip

    owner, source = QObject(), Emitter()
    branch = caps(reg, side="ui").branch(owner=owner)
    calls, pulses = [], []
    branch.connect(source.changed, calls.append, latest=True)
    branch.timer(2, lambda: pulses.append(1))
    for value in range(100):
        source.changed.emit(value)
    assert not calls
    qtbot.waitUntil(lambda: len(pulses) > 0 and calls == [99])
    source.changed.emit(100)
    sip.delete(owner)
    n = len(pulses)
    qtbot.wait(15)
    assert len(pulses) == n and calls == [99]
    assert not source.receivers(source.changed) and branch.status(READ) == "disposed"


def test_callback_circuit_breaker_is_per_connection(reg, qtbot):
    source, seen = Emitter(), []
    pool = caps(reg, "trips", "ui")
    pool.connect(source.changed, lambda x: 1 / 0)
    pool.connect(source.changed, seen.append)
    for i in range(7):
        source.changed.emit(i)
    assert seen == list(range(7))
    assert source.receivers(source.changed) == 1
    report = reg.runtime_snapshot("trips")
    assert any(item.get("tripped") == 1 for item in report["metrics"])
    assert "ZeroDivisionError" not in repr(report)


def test_session_reader_binds_identity_and_detaches_data(reg, monkeypatch):
    snapshot = {"name": "demo", "session_id": "x", "messages": [{"text": "a"}], "system_prompt": "secret"}
    reg.register(READ, lambda _: lambda **kw: snapshot, surface="tool")
    pool = caps(reg)
    read = pool.session_reader("x", "messages")
    messages = read()
    assert set(messages) == {"messages"}
    messages["messages"][0]["text"] = "changed"
    assert snapshot["messages"][0]["text"] == "a"
    with pytest.raises(ValueError):
        pool.session_reader("x", "extras")
    with pytest.raises(LookupError):
        pool.session_reader("wrong", "name")()
    monkeypatch.setattr(reg, "resolve_declared", lambda _: frozenset())
    reg.invalidate_declared("demo")
    with pytest.raises(CapabilityDenied):
        read()


@pytest.mark.parametrize("commit", [True, False])
def test_candidate_tasks_and_lifetime_are_staged_together(reg, commit):
    log = []
    old = caps(reg)
    old.on_dispose(lambda: log.append("old"))
    with ExitStack() as stack, reg.stage_reload("demo", stack, surface="tool") as publish:
        branch = caps(reg).branch(BG)
        branch.activate(lambda: log.append("start") or (lambda: log.append("end")))
        task = branch[BG](lambda _: log.append("job"))
        if commit:
            with publish():
                pass
        assert not log and not task._future.done()
    if commit:
        task._future.result(2)
        assert log == ["old", "start", "job"]
        reg.release_plugin("demo", surface="tool")
        assert log == ["old", "start", "job", "end"]
    else:
        assert not log and task.cancelled() and task._future.cancelled()
        assert old.status(READ) == "available"


def test_ui_failure_does_not_start_queued_tasks(reg):
    events = []
    with defer_injections():
        child = caps(reg, side="ui").branch(BG)
        child.activate(lambda: events.append(0))
        job = child[BG](lambda _: events.append(1))
        reg.release_plugin("demo", surface="ui")
    assert job.cancelled() and not events


@pytest.mark.parametrize("side", ["tool", "ui"])
def test_real_compute_runs_outside_primary_interpreter_and_returns_to_main(reg, qtbot, side):
    from plugins.qt_frontend.dispatch import install_dispatcher

    install_dispatcher()

    def probe(payload):
        from concurrent import interpreters

        return str(interpreters.get_current().id).encode() + b":" + payload

    delivered = []
    task = caps(reg, side=side)[CPU](
        probe, b"data", on_done=lambda b: delivered.append((threading.current_thread(), b))
    )
    qtbot.waitUntil(lambda: bool(delivered), timeout=5000)
    thread, value = delivered[0]
    assert thread is threading.main_thread()
    assert int(value.split(b":")[0]) > 0 and value.endswith(b":data")
    assert task.snapshot()["status"] == "done"


def test_compute_limits_closure_error_and_recovery(reg, monkeypatch):
    run = caps(reg)[CPU]
    captured = 3
    with pytest.raises(TypeError):
        run(lambda data: data * captured, b"x")
    with pytest.raises(ValueError):
        run(count_bytes, b"x" * (4 * 1024 * 1024 + 1))
    with pytest.raises(ValueError):
        run(count_bytes, object())
    monkeypatch.setattr(ui_core, "post_to_main", lambda fn: fn())
    errors, results = [], []

    def oversized(_):
        return b"x" * (4 * 1024 * 1024 + 1)

    for fn in (oversized, lambda _: object(), lambda _: 1 / 0, count_bytes):
        task = run(fn, b"abc", on_done=results.append, on_error=errors.append)
        task._future.result(5)
    assert results == [b"294"] and len(errors) == 3
    assert not reg._effects


@pytest.mark.parametrize("reason", ["revoke", "close", "replace"])
def test_undelivered_result_releases_large_object_immediately(reg, monkeypatch, reason):
    class Payload:
        pass

    posted, seen, refs = [], [], []
    monkeypatch.setattr(ui_core, "post_to_main", posted.append)

    def create(_):
        value = Payload()
        refs.append(weakref.ref(value))
        return value

    child = caps(reg).branch(BG)
    job = child[BG](create, on_done=seen.append)
    job._future.result(3)
    assert refs[0]() is not None
    if reason == "close":
        child.close()
    elif reason == "revoke":
        monkeypatch.setattr(reg, "resolve_declared", lambda _: set())
        reg.invalidate_declared("demo")
    else:
        # 同一实现重复注册不改变身份，只有更换实现才应使回调失效。
        reg.register(BG, ui_core._task_background, surface="tool")
        assert refs[0]() is not None
        reg.register(BG, lambda host, ctx: ui_core._task_background(host, ctx), surface="tool")
    gc.collect()
    assert refs[0]() is None
    posted.pop()()
    assert not seen


def test_quota_fairness_and_deadline(reg, monkeypatch, qtbot):
    lane = execution._Lane(BG, 2, 1, 3, 5)
    monkeypatch.setattr(execution, "_background", lane)
    release = threading.Event()
    started = threading.Event()
    events = []
    first = caps(reg)[BG]

    def wait(t):
        started.set()
        release.wait(5)

    job = first(wait)
    try:
        assert started.wait(2)
        old = first(lambda _: events.append("old"), key="same")
        new = first(lambda _: events.append("new"), key="same")
        expired = first(lambda _: events.append("timeout"), timeout=0.005)
        with pytest.raises(RuntimeError, match="任务过多"):
            first(lambda _: None)
        other = caps(reg, "peer")[BG](lambda _: events.append("peer"))
        other._future.result(2)
        assert old.cancelled() and events == ["peer"]
        qtbot.wait(10)
    finally:
        release.set()
    for entry in (job, new, expired):
        entry._future.result(3)
    assert events == ["peer", "new"]
    assert expired.snapshot()["status"] == "timeout"
    assert not lane.outstanding and not reg._effects


def test_component_errors_and_timing_are_attributed(reg):
    registry = ComponentReloaderRegistry()

    def fail(_):
        raise SystemExit(4)

    registry.register("commands", fail)
    assert not registry.reload(ReloadContext("bad", None, "commands", False))
    row = next(i for i in reg.runtime_snapshot("bad")["metrics"] if i["operation"] == "reload.commands")
    assert row["error"] and row["max_ns"] > 0


@pytest.mark.parametrize("component", ["ui", "tools"])
def test_real_sdk_schedules_only_published_versions(plugin_reload_host, monkeypatch, component, qtbot):
    import json

    from plugins.tool_runtime.loaders import plugin_tool_loader as tools
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from plugins.tool_runtime.toolkit.registry import ToolRegistry
    from plugins.qt_frontend.dispatch import install_dispatcher
    from tools.eol_guard import write_text_keep_eol as write

    install_dispatcher()
    pm, host = plugin_reload_host
    root = pm._SYSTEM_PLUGIN_DIR
    name = "compute-probe"
    reg = CapabilityRegistry()
    ui = UIPluginRegistry()
    watcher = tools.PluginToolWatcher(ToolRegistry(), roots=[root])
    monkeypatch.setattr(tools, "ensure_plugin_tool_watcher", lambda: watcher)
    monkeypatch.setattr(UIPluginRegistry, "_instance", ui)
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    monkeypatch.setattr("plugins.extension_host.capabilities.resolve._resolve_host", lambda *args: None)
    monkeypatch.setattr("drifox_zero.capabilities.bootstrap.ensure_registered", lambda _: None)
    calls = []
    surface = "ui" if component == "ui" else "tool"
    reg.register(CPU, ui_core._task_compute, surface=surface)
    reg.register(READ, lambda _: calls.append, surface=surface)
    target = root / name
    manifest = target / ".drifox-plugin/plugin.json"
    manifest.parent.mkdir(parents=True)
    write(manifest, json.dumps({"name": name, "api_version": 2, "capabilities": [CPU, READ]}))
    entry = target / component / ("__init__.py" if component == "ui" else "entry.py")
    entry.parent.mkdir()

    def load(n, broken=False):
        method = "register_ui" if component == "ui" else "register"
        code = f"""from drifox_zero.sdk import pool_for
def calculate(data):
    return data.upper()
def {method}(registry):
    child=pool_for().branch("task.compute","session.read")
    record=child["session.read"]
    child.activate(lambda:record({n}))
    child["task.compute"](calculate,b"v{n}",on_done=record)
"""
        if component == "tools":
            code += "    registry.register('compute_probe',{'description':'probe','parameters':{'type':'object','properties':{}}},impl=lambda:child,danger='safe')\n"
        if broken:
            code += "    raise RuntimeError('broken candidate')\n"
        write(entry, code)
        return host._do_single_reload(name, component)[component]

    try:
        assert load(1)
        qtbot.waitUntil(lambda: b"V1" in calls, timeout=5000)
        assert not load(2, True)
        assert load(3)
        qtbot.waitUntil(lambda: b"V3" in calls, timeout=5000)
        assert 1 in calls and 3 in calls and 2 not in calls and b"V2" not in calls
    finally:
        (ui if component == "ui" else watcher).unload_plugin(name)
        reg.clear()
        execution.release_idle()
    assert not reg.runtime_snapshot(name)["scopes"]


def test_assistant_memory_search_stops_on_close(reg, qtbot, monkeypatch):
    from PyQt5.QtWidgets import QWidget
    from plugins.assistant_hub.ui import memory_search

    parent = QWidget()
    qtbot.addWidget(parent)
    monkeypatch.setattr(memory_search, "pool_for", lambda *a, **kw: caps(reg, "assistant_hub", "ui"))
    done, entered = threading.Event(), threading.Event()

    class Manager:
        def search_memory_records(self, aid, wd, query):
            assert threading.current_thread() is not threading.main_thread()
            assert (aid, wd) == ("alpha", "here")
            if query == "wait":
                entered.set()
                done.wait(3)
            return []

    dialog = memory_search.MemorySearchDialog(Manager(), "alpha", "here", parent)
    dialog._query.setText("ok")
    dialog._search()
    qtbot.waitUntil(lambda: dialog._submit.isEnabled())
    assert "没有找到" in dialog._hint.text()
    dialog._query.setText("wait")
    dialog._search()
    try:
        assert entered.wait(2)
        dialog.finished.emit(0)
        assert dialog._tasks is None
        dialog._hint.setText("closed")
    finally:
        done.set()
    qtbot.waitUntil(lambda: not execution.snapshot("assistant_hub")[0]["outstanding"])
    qtbot.wait(10)
    assert dialog._hint.text() == "closed"


def test_dispatch_failure_malformed_exception_and_retirement(reg, monkeypatch):
    class BrokenError(Exception):
        def __str__(self):
            raise ValueError()

    def fail(_):
        raise BrokenError()

    run = caps(reg)[BG]
    task = run(fail)
    task._future.result(2)
    assert task.snapshot()["error"] == "BrokenError"
    monkeypatch.setattr(ui_core, "post_to_main", fail)
    task = run(lambda _: 4, on_done=lambda x: None)
    task._future.result(2)
    assert task.snapshot()["status"] == "error" and not reg._effects
    with ExitStack() as stack, reg.stage_reload("demo", stack, surface="tool"):
        trial = caps(reg)
        for _ in range(10):
            trial[BG](lambda _: None).cancel()
        assert not trial._scope.pending_setups


def test_manifest_can_lower_but_not_raise_host_budgets(reg, monkeypatch):
    from types import SimpleNamespace
    from drifox_zero.contracts.manifest_schema import validate_manifest
    from plugins.extension_host.managers.plugin_manager import PluginManager

    limits = {"max_concurrency": 1, "max_outstanding": 2, "max_compute_bytes": 2, "timeout_ms": 1000}
    bad = {"max_concurrency": False, "max_outstanding": -1, "timeout_ms": 10**8, "threads": 1000}
    normalized, warnings = validate_manifest({"name": "demo", "task_limits": bad})
    assert not normalized["task_limits"] and len(warnings) == 4
    info = SimpleNamespace(manifest={"task_limits": limits})
    monkeypatch.setattr(PluginManager, "_instance", SimpleNamespace(get_plugin=lambda _: info))
    pool = caps(reg)
    with pytest.raises(ValueError, match="清单"):
        pool[CPU](count_bytes, b"abc")
    result = pool[CPU](count_bytes, b"ab")
    result._future.result(4)
    assert result.snapshot()["status"] == "error"  # 输出 b"195" 超出预算
    release, entered = threading.Event(), threading.Event()
    work = pool[BG]

    def wait(t):
        entered.set()
        release.wait(5)

    first = work(wait)
    try:
        assert entered.wait(1)
        second = caps(reg, side="ui")[BG](lambda _: None)
        assert not second._future.running()
        assert execution.snapshot("demo")[0]["queued"] == 1
        with pytest.raises(RuntimeError, match="任务过多"):
            work(lambda _: None)
    finally:
        release.set()
    first._future.result(3)
    second._future.result(3)
    limits.update(max_concurrency=1000, max_outstanding=1000, timeout_ms=1)
    assert execution.snapshot("demo")[0]["limit"] == 64
    assert execution.snapshot("demo")[0]["concurrency"] == 3
    task = work(lambda _: threading.Event().wait(0.01), timeout=10)
    task._future.result(2)
    assert task.cancelled() and task.snapshot()["status"] == "timeout"


def test_trace_collector_lifetime_is_independent(reg, qtbot, monkeypatch):
    from plugins.agent_trace.ui.trace_collector import TraceCollector
    from PyQt5 import sip
    from types import SimpleNamespace

    called = []
    reg.register(
        "stream.subscribe", lambda _: lambda mapping: SimpleNamespace(close=lambda: called.append(1)), surface="ui"
    )
    pool = reg.build_pool(plugin="agent_trace", host=None, surface="ui", declared={"stream.subscribe"})
    a, b = TraceCollector(), TraceCollector()
    monkeypatch.setattr(TraceCollector, "_sync", lambda *a, **kw: None)
    for collector in (a, b):
        collector.attach(object(), None, capabilities=pool)
    assert len(reg.runtime_snapshot("agent_trace")["scopes"]) == 3
    a.detach()
    assert called == [1]
    sip.delete(b)
    assert called == [1, 1]
    assert len(reg.runtime_snapshot("agent_trace")["scopes"]) == 1


def test_packaged_compute_uses_limited_thread_once(reg, monkeypatch):
    import sys

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    results = []
    monkeypatch.setattr(ui_core, "post_to_main", lambda fn: fn())
    run = caps(reg)[CPU]
    run(count_bytes, b"1", on_done=results.append)._future.result(2)
    assert execution.snapshot()[1]["backend"] == "thread"
    assert results == [b"49"]
    job = run(lambda _: "bad", b"")
    job._future.result(2)
    assert job.snapshot()["status"] == "error"


def test_file_tree_index_only_accepts_current_project(reg, monkeypatch, qtbot, tmp_path):
    from importlib import import_module
    from PyQt5.QtWidgets import QLineEdit, QWidget

    cards = import_module("plugins.file-tree.ui.cards")
    monkeypatch.setattr(cards, "pool_for", lambda *a, **kw: caps(reg, "file-tree", "ui"))
    entered, finish = threading.Event(), threading.Event()
    real = cards.build_name_index
    old = tmp_path / "old"
    old.mkdir()
    new = tmp_path / "new"
    new.mkdir()
    (new / "testfile").touch()

    def scan(root, *, is_cancelled):
        if root == str(old):
            entered.set()
            finish.wait(3)
        return real(root, is_cancelled=is_cancelled)

    monkeypatch.setattr(cards, "build_name_index", scan)

    class Tree(QWidget):
        _index_tasks = _index_job = None
        _project_root = str(old)
        _search_edit = QLineEdit()
        _accept_name_index = cards.FileTreeCard._accept_name_index
        _index_failed = cards.FileTreeCard._index_failed

    tree = Tree()
    qtbot.addWidget(tree)
    qtbot.addWidget(tree._search_edit)
    cards.FileTreeCard._start_name_index_build(tree)
    first = getattr(tree, "_index_job")
    assert first is not None
    try:
        assert entered.wait(1)
        cards.FileTreeCard._invalidate_name_index(tree)
        tree._project_root = str(new)
        cards.FileTreeCard._start_name_index_build(tree)
        qtbot.waitUntil(lambda: tree._index_job is None)
    finally:
        finish.set()
    first._future.result(2)
    assert first.cancelled()
    assert tree._name_index["items"] == [("testfile", str(new / "testfile"))]


def test_running_task_does_not_keep_closed_panel_alive(reg, qtbot):
    class Panel:
        def update(self, data):
            raise AssertionError("closed")

    pool = caps(reg).branch(BG)
    panel = Panel()
    ref = weakref.ref(panel)
    started, release = threading.Event(), threading.Event()

    def hold(handle):
        started.set()
        release.wait(5)

    task = pool[BG](hold, on_done=panel.update)
    try:
        assert started.wait(1)
        pool.close()
        del panel
        gc.collect()
        assert ref() is None
        assert task.cancelled()
    finally:
        release.set()
    task._future.result(2)


def test_quota_includes_results_waiting_for_delivery(reg, monkeypatch):
    lane = execution._Lane(BG, 1, 1, 1, 2)
    monkeypatch.setattr(execution, "_background", lane)
    posted, seen = [], []
    monkeypatch.setattr(ui_core, "post_to_main", posted.append)
    run = caps(reg)[BG]
    first = run(lambda _: 1, on_done=seen.append, key="preview")
    first._future.result(2)
    with pytest.raises(RuntimeError, match="任务过多"):
        run(lambda _: 2, on_done=seen.append)
    replacement = run(lambda _: 3, on_done=seen.append, key="preview")
    replacement._future.result(2)
    for callback in posted:
        callback()
    assert first.cancelled() and seen == [3] and not lane.outstanding
