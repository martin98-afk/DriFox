"""真实会话派发、插件注册表版本与打包路径。"""

import sys
from dataclasses import replace

import pytest

from drifox_zero import turns
from plugins.conversation_engine.core.conversation import events as ev
from plugins.conversation_engine.core.conversation.service import ConversationService
from plugins.extension_host.managers.plugin_manager import (
    _assert_writable_plugin_target,
    _resolve_system_plugin_dir,
    _standalone_ui,
)
from plugins.tool_runtime.toolkit.registry import ToolRegistry
from tools.eol_guard import write_text_keep_eol as write


def test_dispatch_pins_tools_between_turns_until_release():
    registry = ToolRegistry()
    assert registry.register("sample", {}, danger="safe", impl=lambda: 1, source="plugin:demo")
    history = []

    def dispatch(session, request):
        history.append((session, registry.get("sample").impl()))

    service = ConversationService(dispatcher=dispatch)
    service.send("first", "start")
    for number, name in ((2, "second"), (3, "third")):
        old = registry.snapshot()
        updated = replace(old["sample"], impl=lambda n=number: n)
        registry.replace_plugin_tools("demo", old, {"sample": updated}, None)
        service.send(name, "start")
        assert turns.current() is None
    for name in ("first", "second", "third"):
        service.publish(name, ev.RUN_FINISHED, {"ok": True})
        service.send(name, "again")
        service.publish(name, ev.RUN_FINISHED, {"ok": True})
    assert history == [("first", 1), ("second", 2), ("third", 3)] * 2
    registry.unregister_by_source("plugin:other")
    assert service.session_version("first").run(lambda: registry.get("sample").impl()) == 1
    registry.unregister_by_source("plugin:demo")
    assert service.session_version("first").run(registry.get, "sample") is None


def test_nested_notifications_stop_and_release_use_target_session():
    seen = []

    def record(session, *args):
        seen.append((session, turns.current()))

    service = ConversationService(dispatcher=record, stopper=record)
    service.add_release_hook(record)
    service.add_question_listener(record)
    subscription = service.subscribe("a", record)
    service.send("a", "first")
    a = service.session_version("a")
    a.run(service.send, "b", "second")
    b = service.session_version("b")
    assert a is not b
    b.run(service.publish, "a", ev.QUESTION_REQUESTED, {"call_id": "id"})
    b.run(service.stop, "a")
    subscription.unsubscribe()
    assert b.run(service.release_runtime, "a")
    assert a.run(service.stop, "b")
    assert a.run(service.release_runtime, "b")
    assert len(seen) >= 10
    assert all(value is (a if session == "a" else b) for session, value in seen)
    assert turns.current() is None


def test_packaged_watch_root_and_read_only_guard_use_real_path(tmp_path, monkeypatch):
    resources = tmp_path / "Resources/plugins"
    resources.mkdir(parents=True)
    frameworks = tmp_path / "Frameworks"
    frameworks.mkdir()
    try:
        (frameworks / "plugins").symlink_to(resources, target_is_directory=True)
    except OSError:
        pytest.skip("无法创建目录链接")
    monkeypatch.setattr(sys, "_MEIPASS", str(frameworks), raising=False)
    assert _resolve_system_plugin_dir() == resources.resolve()
    with pytest.raises(PermissionError):
        _assert_writable_plugin_target(resources / "test")


def test_simple_windows_are_identified_without_import(tmp_path):
    entry = tmp_path / "ui/__init__.py"
    entry.parent.mkdir()
    source = 'raise RuntimeError()\ndef register_ui(r):\n    r["ui.slots"]("register",slot="window",entry_id="view",widget_class=Window,title="Hello")\n'
    write(entry, source)
    assert _standalone_ui(tmp_path, "x") == {"windows": [{"id": "view", "title": "Hello"}]}
    write(entry, source + '    r.register_message_factory("x","view",factory)\n')
    assert _standalone_ui(tmp_path, "x") is None


def test_version_follows_queued_work_without_leaking_to_next_event():
    from plugins.foundation.infra.dispatch import MainLoop, TaskPool

    loop = MainLoop()
    pool = TaskPool()
    session = turns.Version()
    seen = []

    class Task:
        def run(self):
            assert turns.current() is session
            loop.post(lambda: seen.append(turns.current()))

    try:
        session.run(pool.start, Task()).result(timeout=3)
        loop.post(lambda: seen.append(turns.current()))
        assert loop.wait(lambda: len(seen) == 2, 3000)
        assert seen == [session, None]
    finally:
        pool._executor.shutdown()


def test_ui_startup_yields_on_cumulative_cost(monkeypatch, qapp):
    from functools import partial
    from types import SimpleNamespace

    from plugins.qt_frontend import dependencies, main_widget

    pending = []
    calls = []
    now = [0.0]

    def load(name, path):
        calls.append(name)
        now[0] += 0.003
        return True

    window = SimpleNamespace(
        _UI_PLUGIN_FRAME_BUDGET_MS=8,
        _safe_timer_call=lambda callback: callback(),
        _release_deferred_after_plugin_load=lambda: None,
        _release_welcome_build_hold=lambda: None,
    )
    window._load_ui_plugins_step = partial(main_widget.OpenAIChatToolWindow._load_ui_plugins_step, window)
    monkeypatch.setattr(dependencies, "ui_startup", SimpleNamespace(load=load))
    monkeypatch.setattr(main_widget, "time", SimpleNamespace(perf_counter=lambda: now[0]))
    monkeypatch.setattr(main_widget, "QTimer", SimpleNamespace(singleShot=lambda ms, cb: pending.append(cb)))
    window._load_ui_plugins_step([(i, None) for i in range(5)], 0, 0, lambda: calls.append("done"))
    assert calls == [0, 1, 2]
    pending.pop()()
    assert calls == [0, 1, 2, 3, 4, "done"]
    assert not pending


def test_live_stream_shared_commit_and_rollback(monkeypatch):
    from weakref import WeakSet

    from drifox_zero import live
    from drifox_zero.loaders.live_source import ReloadTransaction
    from plugins.conversation_engine.core.conversation.runtime import SessionStream

    monkeypatch.setattr(live, "_handles", WeakSet())
    service = ConversationService(dispatcher=lambda *_: None)
    service.send("active", "start")
    previous = service.session_version("active")
    stream = service._runtimes["active"].stream
    service.publish("active", ev.STREAM_CHUNK, {"text": "开"})
    service.publish("active", ev.REASONING, {"text": "想"})

    class Updated(SessionStream):
        LIVE_SCHEMA = 2

    class Invalid(Updated):
        LIVE_SCHEMA = 3

        @classmethod
        def restore_live(cls, version, data):
            assert version == 2
            return super().restore_live(1, data)

        def validate_live(self):
            return False

    with ReloadTransaction() as undo:
        live.rebuild(SessionStream, Updated, undo)
        undo.commit()
    assert type(stream._value) is Updated
    previous.run(service.publish, "active", ev.STREAM_CHUNK, {"text": "始"})
    with pytest.raises(ValueError, match="校验失败"), ReloadTransaction() as undo:
        live.rebuild(Updated, Invalid, undo)
    turns.Version().run(service.publish, "active", ev.STREAM_CHUNK, {"text": "。"})
    assert service.frontend_snapshot("active")["stream"] == {"text": "开始。", "reasoning": "想"}
    assert type(stream._value) is Updated
    with pytest.raises(RuntimeError, match="invoke"):
        _ = stream.current


def test_stream_writer_waits_for_failed_publication(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from weakref import WeakSet

    from drifox_zero import live
    from drifox_zero.loaders.live_source import ReloadTransaction
    from plugins.conversation_engine.core.conversation.runtime import SessionStream

    class Updated(SessionStream):
        LIVE_SCHEMA = 2

    monkeypatch.setattr(live, "_handles", WeakSet())
    stream = live.LiveObject(SessionStream(), shared=True)
    stream.invoke("append", "text", "A")
    entered = Event()

    def append():
        entered.set()
        stream.invoke("append", "text", "B")

    with ThreadPoolExecutor(1) as pool:
        with ReloadTransaction() as undo:
            live.rebuild(SessionStream, Updated, undo)
            future = pool.submit(append)
            assert entered.wait(2)
            assert not future.done()
        future.result(timeout=2)
    assert type(stream._value) is SessionStream
    assert stream.invoke("snapshot") == {"text": "AB"}


def test_provider_and_agent_versions_respect_revocation(monkeypatch):
    from plugins.conversation_engine.core.conversation.agent import AgentManager
    from plugins.conversation_engine.registries.provider_registry import ProviderDef, ProviderRegistry

    monkeypatch.setattr(AgentManager, "_load_agents", lambda _: None)
    agents = AgentManager()
    agents._agents["a"] = first = object()
    agents._plugin_agents["demo"] = {"a"}
    registry = ProviderRegistry()
    registry._warmup_done = True
    original = ProviderDef(name="p")
    assert registry.register(original, source="plugin:demo")
    old = turns.Version()
    candidate = ProviderRegistry()
    replacement = replace(original, default_model="updated")
    assert candidate.register(replacement, source="plugin:demo")
    registry.publish_reload("plugin:demo", registry.snapshot(), candidate)
    agents._preserve_agents()
    agents._agents["a"] = second = object()
    new = turns.Version()
    assert old.run(registry.get, "p") is original
    assert new.run(registry.get, "p") is replacement
    assert old.run(agents.get_agent, "a") is first
    assert new.run(agents.get_agent, "a") is second
    agents.set_agent_item_enabled("demo", "a", False)
    registry.clear_source("plugin:demo")
    assert old.run(registry.get, "p") is None
    assert old.run(agents.list_agents) == []


def test_registry_name_copies_follow_reload_and_revocation():
    registry = ToolRegistry()
    for name in ("z", "a"):
        assert registry.register(name, {}, danger="safe", source="plugin:demo")
    versions = []
    registry.on_change(versions.append)
    old = turns.Version()
    before = registry.snapshot()
    names = registry.names()
    assert names == ["a", "z"]
    names.clear()
    with registry.notify_batch():
        registry.replace_plugin_tools("demo", before, {"b": replace(before["z"], name="b")}, None)
        assert versions == [2]
    assert versions == [2, 5]
    assert registry.names() == ["b"]
    assert old.run(registry.names) == ["a", "z"]
    assert old.run(registry.get, name="z") is before["z"]
    assert old.run(registry.has, "a")
    assert registry.get(name="z") is None
    assert registry.unregister_by_source("plugin:demo") == 1
    assert registry.names() == old.run(registry.names) == []
    assert registry.register("c", {}, danger="safe", source="plugin:demo")
    assert registry.names() == ["c"]
    registry.clear()
    assert registry.names() == []
