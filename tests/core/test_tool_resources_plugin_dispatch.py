# -*- coding: utf-8 -*-
"""
ToolResources 端到端分发测试（插件化工具系统）

覆盖（T2 计划 P3 + P4）：
P3 — 分发链路：
- 插件工具经 bind() 全链路执行，tool_ctx 注入 workdir/session_id/call_id/services/env
- impl 收到 args kwargs
- 旧风格 impl(**kwargs) 兼容（无 tool_ctx 参数）
- impl 返回 ToolResult 透传；返回 str/其他 → 包装为 ToolResult(True, str)
P4 — 异常路径：
- 未知工具 → "Unknown tool: xxx"（success=False）
- 缺 required 参数（registry schema 单一数据源）→ "Missing required arguments"
- impl 抛异常 → "Execution error: ..."（success=False）
- MCP 工具未连接 → "MCP 未连接"错误

运行: python -m pytest tests/core/test_tool_resources_plugin_dispatch.py -v
"""
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from plugins.tool_backend.toolkit.registry import ToolRegistry


pytestmark = pytest.mark.usefixtures("isolated_tools")


class _FakeBuiltinTools:
    """ToolResources.is_valid/_try_recover_mcp_prefix 所需的最小编成对象。

    非 QObject：sip.isdeleted() 抛异常 → is_valid 走 except pass → True。
    _mcp_manager 提供 is_connected=False 的假 MCP 管理器（生产单例恒存在）。
    """

    def __init__(self, workdir="/wd"):
        self.workdir = workdir
        self._mcp_manager = _FakeMcpManager(connected=False)
        self._lsp_tools = None
        self._team_window_id = ""
        self._team_agent_name = ""


class _FakeMcpManager:
    def __init__(self, connected=False):
        self.is_connected = connected
        self._connections = {}


def _new_resources(**overrides):
    """轻量构造 ToolResources（__new__ 绕过 __init__，仅初始化 execute 路径依赖）。"""
    ex = object.__new__(__import__("plugins.tool_backend.execution.resources", fromlist=["ToolResources"]).ToolResources)
    ex._builtin_tools = overrides.get("builtin_tools", _FakeBuiltinTools())
    ex._backend = None
    ex._lock = threading.Lock()
    ex._session_id = overrides.get("session_id", "sess-1")
    ex._call_id = overrides.get("call_id", "call-1")
    ex._workdir = overrides.get("workdir", "/wd")
    ex._workdir_user_set = True
    ex._sub_agent_manager = None
    ex._window_state = {}
    ex._window_state_lock = threading.Lock()
    ex._file_recorder = None
    return ex


def _register(name, schema, impl, **meta):
    """向 registry 注册插件工具"""
    return ToolRegistry.get_instance().register(
        name, schema, impl=impl, danger="safe", source="plugin:test", **meta
    )


def _schema(name, required=None):
    fn = {"name": name, "parameters": {"type": "object", "properties": {}}}
    if required:
        fn["parameters"]["required"] = required
    return {"type": "function", "function": fn}


class TestPluginDispatch:
    """P3：插件工具端到端分发"""

    def test_tool_ctx_injected(self):
        """tool_ctx 注入 workdir/session_id/call_id/services/env"""
        captured = {}

        def impl(tool_ctx, **kwargs):
            captured["ctx"] = tool_ctx
            return "ok"

        _register("t_ctx", _schema("t_ctx"), impl)
        ex = _new_resources(workdir="/proj", session_id="s9", call_id="c9")

        ex._backend = SimpleNamespace(_window_id="chat-a", hook_manager=None, session_manager=None)
        r = ex.bind("t_ctx")({})
        assert r.success
        ctx = captured["ctx"]
        assert ctx["workdir"] == "/proj"
        assert ctx["window_id"] == "chat-a"
        assert ctx["session_id"] == "s9"
        assert ctx["call_id"] == "c9"
        # services 注入窗口级状态容器（插件自包含关键）
        assert callable(ctx["services"]["window_state"]["get"])
        assert callable(ctx["services"]["window_state"]["set"])
        assert callable(ctx["services"]["window_state"]["delete"])
        # env 注入
        assert isinstance(ctx["env"], dict)
        assert "app_data_dir" in ctx["env"]

    @pytest.mark.parametrize("temporary", [False, True])
    def test_workspace_context_uses_originating_session(self, temporary):
        captured = {}

        def impl(tool_ctx, **kwargs):
            captured.update(tool_ctx)
            return "ok"

        _register("workspace", _schema("workspace"), impl, metadata={"project_workspaces": True})
        ex = _new_resources(workdir="/other", session_id="s9")
        ex._backend = SimpleNamespace(
            _window_id="chat-a",
            hook_manager=None,
            session_manager=None,
            get_session_project=lambda sid: "demo" if sid == "s9" else "other",
            get_session_workdir=lambda sid: "/demo" if sid == "s9" else "/other",
            get_current_session=lambda sid: SimpleNamespace(is_temp=temporary),
            memory_manager=SimpleNamespace(additional_workspaces=lambda project, root: [root + "-extra"]),
        )
        assert ex.bind("workspace")({}).success
        assert captured["project"] == "demo"
        assert captured.get("additional_workspaces", []) == ([] if temporary else ["/demo-extra"])

    def test_background_session_does_not_inherit_foreground_team(self, monkeypatch):
        from plugins.tool_backend.team.team_manager import TeamManager

        manager = SimpleNamespace(is_team_member=lambda sid: sid == "foreground")
        monkeypatch.setattr(TeamManager, "get_instance", lambda: manager)
        ex = _new_resources(session_id="background")
        ex._builtin_tools._team_window_id = "foreground"
        ex._builtin_tools._team_agent_name = "leader"
        ex._backend = SimpleNamespace(
            _window_id="foreground",
            hook_manager=None,
            chat_engine=SimpleNamespace(_current_agent="leader"),
            session_runner=lambda sid: SimpleNamespace(engine=SimpleNamespace(_current_agent="")),
        )
        captured = {}

        def impl(tool_ctx, **kwargs):
            captured.update(tool_ctx)
            return "ok"

        _register("check_identity", _schema("check_identity"), impl)
        assert ex.bind("check_identity")({}).success
        assert not captured["team_window_id"] and not captured["team_agent_name"]
        assert not ex._check_team_member("background")
        assert not ex._current_agent_name(session_id="background")

    def test_impl_receives_kwargs(self):
        """impl 收到 args 的 kwargs"""
        received = {}

        def impl(tool_ctx, **kwargs):
            received.update(kwargs)
            return "ok"

        _register("t_kw", _schema("t_kw"), impl)
        ex = _new_resources()
        ex.bind("t_kw")({"path": "a.py", "startline": 3})
        assert received == {"path": "a.py", "startline": 3}

    def test_legacy_impl_without_tool_ctx(self):
        """旧风格 impl(**kwargs) 兼容：签名无 tool_ctx 时不注入"""
        received = {}

        def impl(**kwargs):
            received.update(kwargs)
            return "legacy"

        _register("t_legacy", _schema("t_legacy"), impl)
        ex = _new_resources()
        r = ex.bind("t_legacy")({"x": 1})
        assert r.success
        assert r.content == "legacy"
        assert received == {"x": 1}

    def test_toolresult_passthrough(self):
        """impl 返回 ToolResult 透传（含 diff 等扩展字段）"""
        from plugins.tool_backend.toolkit.result import ToolResult

        def impl(tool_ctx, **kwargs):
            return ToolResult(True, content="done", diff="--- a/x\n+++ b/x\n+new")

        _register("t_tr", _schema("t_tr"), impl)
        ex = _new_resources()
        r = ex.bind("t_tr")({})
        assert r.success
        assert r.content == "done"
        assert r.diff == "--- a/x\n+++ b/x\n+new"

    def test_str_result_wrapped(self):
        """impl 返回 str → 包装为 ToolResult(True, str)"""
        _register("t_str", _schema("t_str"), lambda tool_ctx, **kw: "wrapped")
        ex = _new_resources()
        r = ex.bind("t_str")({})
        assert r.success
        assert r.content == "wrapped"

    def test_window_state_isolated_per_executor(self):
        """两个 executor 的 window_state 互不干扰（分发注入的是实例级容器）"""
        ex_a = _new_resources()
        ex_b = _new_resources()
        ex_a.window_state_set("k", "A")
        ex_b.window_state_set("k", "B")
        assert ex_a.window_state_get("k") == "A"
        assert ex_b.window_state_get("k") == "B"


class TestErrorPaths:
    """P4：异常路径"""

    def test_unknown_tool(self):
        """未知工具 → Unknown tool: xxx（success=False）"""
        ex = _new_resources()
        r = ex.bind("no_such_tool_xyz")({})
        assert not r.success
        assert "Unknown tool: no_such_tool_xyz" in r.error

    def test_missing_required_args(self):
        """registry schema required 缺失 → Missing required arguments"""
        def impl(tool_ctx, **kwargs):
            return "ok"

        _register("t_req", _schema("t_req", required=["command"]), impl)
        ex = _new_resources()
        r = ex.bind("t_req")({})
        assert not r.success
        assert "Missing required arguments" in r.error
        assert "command" in r.error

    @pytest.mark.parametrize(
        ("spec", "allowed"),
        [({"type": "array"}, True), ({"type": "array", "minItems": 1}, False), ({"type": "string"}, False)],
    )
    def test_empty_required_array(self, spec, allowed):
        schema = _schema("t_array", required=["items"])
        schema["function"]["parameters"]["properties"]["items"] = spec
        _register("t_array", schema, lambda **kwargs: "ok")
        executor = _new_resources()
        assert executor.bind("t_array")({"items": []}).success is allowed
        assert not executor.bind("t_array")({}).success

    @pytest.mark.parametrize("value,allowed", [(False, True), (0, True), ("", False), (None, False), ([], False)])
    def test_required_union_preserves_zero_and_false(self, value, allowed):
        schema = _schema("t_union", required=["value"])
        schema["function"]["parameters"]["properties"]["value"] = {
            "anyOf": [{"type": "boolean"}, {"type": "integer"}, {"type": "string"}]
        }
        _register("t_union", schema, lambda **kwargs: "ok")
        assert _new_resources().bind("t_union")({"value": value}).success is allowed

    def test_required_satisfied_passes(self):
        """required 参数齐全 → 正常执行（不误报缺失）"""
        def impl(tool_ctx, **kwargs):
            return f"ran {kwargs['command']}"

        _register("t_req2", _schema("t_req2", required=["command"]), impl)
        ex = _new_resources()
        r = ex.bind("t_req2")({"command": "ls"})
        assert r.success
        assert r.content == "ran ls"

    def test_impl_exception(self):
        """impl 抛异常 → Execution error（success=False）"""
        def impl(tool_ctx, **kwargs):
            raise ValueError("boom")

        _register("t_boom", _schema("t_boom"), impl)
        ex = _new_resources()
        r = ex.bind("t_boom")({})
        assert not r.success
        assert "Execution error" in r.error
        assert "boom" in r.error

    def test_mcp_not_connected(self):
        """mcp__ 工具未连接 → MCP 未连接错误"""
        ex = _new_resources()
        r = ex.bind("mcp__server__tool")({})
        assert not r.success
        assert "MCP" in r.error


class _FakeSessionStore:
    """FileOperationRecorder 所需的最小内存版 SessionStore。"""

    def __init__(self):
        self.rows = []
        self._next_id = 0

    def record_file_operation(self, session_id, call_id, tool_name, file_path, backup_path):
        self._next_id += 1
        self.rows.append({
            "id": self._next_id,
            "session_id": session_id,
            "call_id": call_id,
            "tool_name": tool_name,
            "file_path": file_path,
            "backup_path": backup_path,
        })
        return True

    def get_file_operations_by_call_id(self, session_id, call_id):
        return [
            r for r in self.rows
            if r["session_id"] == session_id and r["call_id"] == call_id
        ]

    def remove_file_operation(self, session_id, call_id):
        before = len(self.rows)
        self.rows = [
            r for r in self.rows
            if not (r["session_id"] == session_id and r["call_id"] == call_id)
        ]
        return before - len(self.rows)


def _write_executor(tmp_path, name, impl):
    """构造挂有真实 FileOperationRecorder 的写入组工具执行器。"""
    from plugins.foundation.utils.file_operation_recorder import FileOperationRecorder

    _register(name, _schema(name), impl, group="文件写入")
    store = _FakeSessionStore()
    rec = FileOperationRecorder(session_store=store)
    rec._backup_base_dir = tmp_path / "backups" / "edits"
    ex = _new_resources(
        builtin_tools=_FakeBuiltinTools(workdir=str(tmp_path)),
        workdir=str(tmp_path),
        session_id="sess-1",
    )
    ex._file_recorder = rec
    return ex, store, rec


class TestWriteGroupBackupCleanup:
    """写入组工具失败后不留执行前备份与数据库记录。"""

    def test_failed_result_cleans_backup(self, tmp_path):
        from plugins.tool_backend.toolkit.result import ToolResult

        target = tmp_path / "a.txt"
        target.write_text("old\n", encoding="utf-8")
        created = []
        observed = {}

        def fail_impl(tool_ctx, **kwargs):
            observed["backup_exists"] = bool(created) and Path(created[0]).exists()
            return ToolResult(False, error="oldString not found")

        ex, store, rec = _write_executor(tmp_path, "t_wfail", fail_impl)
        original = rec.record_operation

        def spy(*args, **kwargs):
            path = original(*args, **kwargs)
            created.append(path)
            return path

        rec.record_operation = spy

        r = ex.bind("t_wfail", call_id="call-fail")({"path": "a.txt"})

        assert not r.success
        assert observed["backup_exists"] is True
        assert created[0] and not Path(created[0]).exists()
        assert store.rows == []
        assert list((tmp_path / "backups").rglob("*.bak")) == []
        assert target.read_text(encoding="utf-8") == "old\n"

    def test_successful_result_keeps_before_and_after(self, tmp_path):
        from plugins.tool_backend.toolkit.result import ToolResult

        target = tmp_path / "a.txt"
        target.write_text("old\n", encoding="utf-8")

        def ok_impl(tool_ctx, **kwargs):
            target.write_text("new\n", encoding="utf-8")
            return ToolResult(True, content="ok")

        ex, store, _rec = _write_executor(tmp_path, "t_wsucc", ok_impl)

        r = ex.bind("t_wsucc", call_id="call-ok")({"path": "a.txt"})

        assert r.success
        assert len(store.rows) == 1
        backup = Path(store.rows[0]["backup_path"])
        assert backup.exists()
        assert backup.read_text(encoding="utf-8") == "old\n"
        after = backup.with_suffix(".after.bak")
        assert after.read_text(encoding="utf-8") == "new\n"

    def test_exception_cleans_backup(self, tmp_path):
        target = tmp_path / "a.txt"
        target.write_text("old\n", encoding="utf-8")

        def boom_impl(tool_ctx, **kwargs):
            raise RuntimeError("boom")

        ex, store, _rec = _write_executor(tmp_path, "t_wboom", boom_impl)

        r = ex.bind("t_wboom", call_id="call-boom")({"path": "a.txt"})

        assert not r.success
        assert "Execution error" in r.error
        assert store.rows == []
        assert list((tmp_path / "backups").rglob("*.bak")) == []

    def test_tool_changed_after_approval_cleans_backup(self, tmp_path):
        from plugins.tool_backend.toolkit.result import ToolResult

        target = tmp_path / "a.txt"
        target.write_text("old\n", encoding="utf-8")
        ex, store, _rec = _write_executor(
            tmp_path, "t_wchanged", lambda tool_ctx, **kw: ToolResult(True, content="ok")
        )

        class _Expected:
            name = "t_wchanged"

        r = ex.bind("t_wchanged", call_id="call-changed", context={"_expected_entry": _Expected()})({"path": "a.txt"})

        assert not r.success
        assert "审批期间工具已变更" in r.error
        assert store.rows == []
        assert list((tmp_path / "backups").rglob("*.bak")) == []


def test_takeover_never_collects_executor_results_for_recommendations(monkeypatch):
    from plugins.tool_backend.runtime import capability_management
    from plugins.foundation.utils.config import Settings

    cfg = SimpleNamespace(
        ai_capability_management=SimpleNamespace(value=False),
        ai_capability_state=SimpleNamespace(value={}),
        llm_enabled_skills=SimpleNamespace(value=[]),
        pinned_tools=SimpleNamespace(value=[]),
    )
    monkeypatch.setattr(Settings, "get_instance", lambda: cfg)
    _register("lookup", _schema("lookup"), lambda **kwargs: "private-output")
    executor = _new_resources()
    assert executor.bind("lookup")({}).success
    assert not hasattr(executor, "_capability_history")
    cfg.ai_capability_management.value = True
    for _ in range(2):
        assert executor.bind("lookup")({"query": "private-input"}).success
    assert not hasattr(executor, "_capability_history")
    assert not capability_management.manage({"action": "review"}).success


def test_team_tool_rechecks_membership_at_dispatch(monkeypatch):
    from unittest.mock import Mock

    tool = Mock(return_value="ok")
    _register("only_member", _schema("only_member"), tool, team_only=True)
    executor = _new_resources()
    monkeypatch.setattr(executor, "_check_team_member", lambda sid: False)
    assert not executor.bind("only_member")({}).success
    tool.assert_not_called()
    monkeypatch.setattr(executor, "_check_team_member", lambda sid: sid == "sess-1")
    assert executor.bind("only_member")({}).success
    tool.assert_called_once()


@pytest.mark.parametrize(
    ("spec", "value", "allowed"),
    [
        ({"type": "boolean"}, False, True),
        ({"type": "number"}, 0, True),
        ({"type": "integer", "minimum": 1}, 0, False),
        ({"type": "boolean"}, 0, False),
        ({"type": "integer", "$ref": "#/definitions/missing"}, 0, False),
        ({"type": "string"}, "", False),
    ],
)
def test_required_falsy_value_matches_schema(spec, value, allowed):
    schema = _schema("t_value", required=["value"])
    schema["function"]["parameters"]["properties"]["value"] = spec
    _register("t_value", schema, lambda **kwargs: "ok")
    assert _new_resources().bind("t_value")({"value": value}).success is allowed


def test_hook_aliases_do_not_mutate_edits_or_corrections():
    from plugins.hook_dispatch.tool_hooks import _hook_tool_input

    for key in ("edits", "corrections"):
        args = {key: [{"oldString": "a", "newString": "b"}]}
        for pre in (True, False):
            normalized = _hook_tool_input(args, pre=pre)
            assert normalized[key][0]["old_string"] == "a"
            normalized[key][0]["newString"] = "changed"
            assert args == {key: [{"oldString": "a", "newString": "b"}]}
        assert _hook_tool_input({key: None}, pre=True)[key] is None


def test_large_nested_args_not_stringified_for_debug():
    from plugins.tool_backend.execution.binding import _brief_args

    class Item:
        def __repr__(self):
            raise AssertionError("不应遍历嵌套参数")

    assert "len=1000" in _brief_args({"edits": [Item()] * 1000})


@pytest.fixture
def versioned_tools(tmp_path):
    from importlib import import_module

    executor, store, recorder = _write_executor(tmp_path, "legacy_write", lambda **kw: None)

    class Register:
        def register(self, *args, **kwargs):
            ToolRegistry.get_instance().register(*args, **kwargs, source="plugin:system-core")

    import_module("plugins.system-core.tools.file_tools").register(Register())
    return executor, store, recorder


def test_native_tool_history(versioned_tools, tmp_path, monkeypatch):
    from plugins.foundation.utils.file_versions import read_snapshot

    executor, store, recorder = versioned_tools
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    target = tmp_path / "note.txt"
    path = "~/note.txt"
    for name, args in [
        ("write", {"content": "abc\n"}),
        ("edit", {"oldString": "abc", "newString": "def"}),
        ("multi_edit", {"edits": [{"oldString": "def", "newString": "ghi"}]}),
    ]:
        before = target.read_bytes() if target.exists() else None
        result = executor.bind(name, call_id=f"outer:{name}")({"description": "检查备份", "path": path, **args})
        assert result.success, result.error
        row = store.rows[-1]
        assert row["file_path"] == str(target.resolve())
        assert row["call_id"] == f"outer:{name}"
        backup = Path(row["backup_path"])
        assert backup.suffix == ".dfx"
        assert read_snapshot(backup) == before
        assert read_snapshot(backup, True) == target.read_bytes()
    assert len(store.rows) == 3
    assert recorder.rollback_operations(store.rows, keep_backups=True).success_count == 1
    assert not target.exists()


def test_native_database_failure_blocks_write(versioned_tools, tmp_path):
    executor, store, _ = versioned_tools
    store.record_file_operation = lambda **kwargs: False
    result = executor.bind("write", call_id="failed")({"description": "检查备份", "path": "missing.txt", "content": "hello"})
    assert not result.success and "索引" in result.error
    assert not (tmp_path / "missing.txt").exists()
    assert not list(tmp_path.rglob("*.dfx"))


def test_native_post_commit_failure_keeps_version(versioned_tools, tmp_path, monkeypatch):
    executor, store, recorder = versioned_tools

    def fail(*args):
        raise RuntimeError("diagnostics")

    monkeypatch.setattr(executor, "_try_auto_lsp_diagnose", fail)
    result = executor.bind("write", call_id="committed")({"description": "检查备份", "path": "note.txt", "content": "hello"})
    assert not result.success and "diagnostics" in result.error
    assert (tmp_path / "note.txt").read_bytes() == b"hello"
    assert recorder.rollback_operations(store.rows, keep_backups=True).success_count == 1
    assert not (tmp_path / "note.txt").exists()


def test_reference_edit_records_original_bytes_once(versioned_tools, tmp_path):
    from plugins.foundation.utils.file_versions import read_snapshot

    executor, store, recorder = versioned_tools
    target = tmp_path / "example.txt"
    original = b"\xef\xbb\xbfone\r\ntwo\r\n"
    target.write_bytes(original)
    args = {"path": target.name, "description": "检查行编辑备份"}
    read = executor.bind("read", call_id="r")(args)
    assert read.success, read.error
    result = executor.bind("edit", call_id="e")({**args, "ref": read.data["ref"], "edits": [{"start_line": 2, "text": "next"}]})
    assert result.success, result.error
    assert len(store.rows) == 1
    assert read_snapshot(store.rows[0]["backup_path"]) == original
    assert read_snapshot(store.rows[0]["backup_path"], True) == target.read_bytes()
    assert recorder.rollback_operations(store.rows, keep_backups=True).success_count == 1
    assert target.read_bytes() == original


def test_binding_cannot_be_replayed_or_redirected():
    calls = []
    name = "probe_single_use"
    _register(name, _schema(name), lambda: calls.append("first") or "ok")
    resources = _new_resources()
    once = resources.bind(name)
    assert once({}).success
    assert not once({}).success
    assert not resources.bind(name, context={"_cancelled": lambda: True})({}).success
    stale = resources.bind(name)
    _register(name, _schema(name), lambda: calls.append("second") or "ok")
    assert not stale({}).success
    assert resources.bind(name)({}).success
    assert calls == ["first", "second"]
