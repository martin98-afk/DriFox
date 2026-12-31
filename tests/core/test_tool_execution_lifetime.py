"""工具执行器退出、并发首次绑定和命令输出解码的回归测试。"""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from types import SimpleNamespace
from unittest.mock import Mock
from weakref import ref

import pytest

from drifox_coding.edits import Store
from plugins.tool_backend import dependencies, toolkit
from plugins.tool_backend.execution.resources import ToolResources
from plugins.tool_backend.toolkit import BuiltinTools, command_runtime
from plugins.tool_backend.toolkit.mcp_tools import MCPClientManager


def test_closed_executor_drops_snapshots_even_with_live_state_callbacks(tmp_path):
    owner = ToolResources(workdir=str(tmp_path))
    other = ToolResources(workdir=str(tmp_path))
    read, write = owner.window_state_get, owner.window_state_set
    cache = Store()
    assert cache.issue((), tmp_path / "demo", b"sample", [(1, 1)])
    write("file_edit_v2", cache)
    other.window_state_set("file_edit_v2", "other")
    saved = ref(cache)
    del cache

    owner.cleanup()
    assert saved() is None
    write("file_edit_v2", Store())  # 已发出的异步任务晚于窗口关闭返回
    assert read("file_edit_v2", "gone") == "gone"
    assert other.window_state_get("file_edit_v2") == "other"
    other.cleanup()


def test_closed_builtin_tools_release_owner_and_its_callbacks(tmp_path):
    class Window:
        def messages(self):
            return []

    window = Window()
    owner = ToolResources(homepage=window, workdir=str(tmp_path))
    owner.set_session_messages_getter(window.messages)
    saved, stale_tools = ref(window), owner.builtin_tools
    del window
    owner.cleanup()
    assert saved() is None
    assert stale_tools._tool_resources is None


def test_invalidated_schema_cache_releases_agent_manager(monkeypatch):
    class Agent:
        pass

    agent = Agent()
    saved = ref(agent)
    monkeypatch.setattr(toolkit, "_CACHE_AGENT_REF", agent)
    monkeypatch.setattr(toolkit, "_CACHE_RESULT", [])
    del agent
    toolkit._invalidate_schema_cache(0)
    assert saved() is None


def test_bound_workdir_and_project_are_consistent_during_a_call(tmp_path, isolated_tools):
    initial, later = str(tmp_path), str(tmp_path / "next")
    backend = SimpleNamespace(
        get_session_workdir=Mock(side_effect=[initial, initial, later, later]),
        get_session_project=Mock(side_effect=["first", "next"]),
        memory_manager=None,
    )
    owner = ToolResources(workdir=initial, backend=backend)

    def invoke(tool_ctx):
        assert tool_ctx["workdir"] == owner.get_workdir() == str(owner.builtin_tools.workdir)
        return tool_ctx["project"]

    name = "test_bound_workspace"
    toolkit.ToolRegistry.get_instance().register(
        name,
        {"type": "function", "function": {"name": name, "parameters": {"type": "object", "properties": {}}}},
        source="plugin:test",
        danger="safe",
        impl=invoke,
        metadata={"legacy_services": [], "project_workspaces": True},
    )
    try:
        # 第一项调用绑定和执行前复核各读一次，下一项调用才读取更新后的目录。
        for expected in ("first", "next"):
            result = owner.bind(name, context={"session_id": "s"})({})
            assert result.success, result.error
            assert result.content == expected
        assert backend.get_session_workdir.call_count == 4
        assert backend.get_session_project.call_count == 2
    finally:
        owner.cleanup()


@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_stopped_while_loading_tool_never_calls_implementation(tmp_path, isolated_tools, monkeypatch, stop):
    owner = ToolResources(workdir=str(tmp_path))
    cancelled = Event()
    called = []

    def interrupted(*args):
        if stop == "cancel":
            cancelled.set()
        else:
            owner.cleanup()
        return frozenset()

    monkeypatch.setattr(owner, "_denied_tools_for_call", interrupted)
    name = "test_interrupted_binding"
    toolkit.ToolRegistry.get_instance().register(
        name,
        {"type": "function", "function": {"name": name, "parameters": {"type": "object", "properties": {}}}},
        source="plugin:test",
        danger="safe",
        impl=lambda: called.append(name),
        metadata={"legacy_services": []},
    )
    try:
        result = owner.bind(name, context={"_cancelled": cancelled.is_set})({})
        assert not called
        assert not result.success
    finally:
        owner.cleanup()


@pytest.fixture
def mcp(monkeypatch):
    cfg = SimpleNamespace(mcp_enabled=SimpleNamespace(value=True))
    plugins = Mock()
    manager = Mock()
    monkeypatch.setattr(dependencies, "base_settings", lambda: cfg)
    monkeypatch.setattr(dependencies, "extensions_manager", lambda: plugins)
    monkeypatch.setattr(MCPClientManager, "get_instance", lambda: manager)
    return plugins, manager


def test_mcp_concurrent_first_access_borrows_once_per_window(tmp_path, mcp):
    plugins, manager = mcp
    owner = BuiltinTools(workdir=str(tmp_path))
    together = Barrier(4, timeout=5)

    def servers():
        together.wait()
        return [{}]

    plugins.get_mcp_servers.side_effect = servers
    with ThreadPoolExecutor(4) as workers:
        assert list(workers.map(lambda _: owner.mcp_manager, range(4))) == [manager] * 4
    manager.acquire.assert_called_once()
    owner.cleanup()
    owner.cleanup()
    manager.release.assert_called_once()
    assert owner.mcp_manager is None


def test_mcp_cleanup_during_config_read_cannot_reopen_owner(tmp_path, mcp):
    plugins, manager = mcp
    owner = BuiltinTools(workdir=str(tmp_path))
    started, resume = Event(), Event()

    def servers():
        started.set()
        assert resume.wait(5)
        return [{}]

    plugins.get_mcp_servers.side_effect = servers
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(lambda: owner.mcp_manager)
        try:
            assert started.wait(5)
            owner.cleanup()
        finally:
            resume.set()
        assert first.result() is None
    manager.acquire.assert_not_called()
    manager.release.assert_not_called()


def test_ascii_command_output_does_not_parse_command(monkeypatch):
    parsed = Mock()
    monkeypatch.setattr(command_runtime, "_extract_cmd_name", parsed)
    data = bytes(range(128)) * 1024
    assert command_runtime._smart_decode(data, "rg result") == data.decode("ascii")
    parsed.assert_not_called()


@pytest.mark.parametrize(
    ("command", "data", "expected"),
    [
        ("type", b"", ""),
        ("type", "中文".encode("gbk"), "中文"),
        ("git status", "中文".encode("gbk"), "中文"),
        ("type", "目录\r\n".encode(), "目录\r\n"),
        ("python", "目录\0\0".encode(), "目录\0\0"),
        ("type", "目录\0\0".encode(), "目录\0\0".encode().decode("gbk", errors="replace")),
    ],
)
def test_command_output_retains_encoding_rules(command, data, expected):
    assert command_runtime._smart_decode(data, command) == expected
