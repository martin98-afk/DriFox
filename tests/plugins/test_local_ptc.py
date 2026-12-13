"""真实插件加载、Worker 审批、ToolExecutor、QuickJS 进程与结果隔离。"""

import json
import multiprocessing
import time
from pathlib import Path

import pytest

from app.core.tools.tool_executor import ToolExecutor
from app.core.workers.chat_worker import OpenAIChatWorker
from app.plugins.loaders.plugin_tool_loader import _run_register
from app.tools.registry import ToolRegistry


@pytest.fixture
def worker(tmp_path, monkeypatch):
    # 本夹具只装两组真实工具，不让别名查询启动全局 watcher 并污染后续测试。
    monkeypatch.setattr("app.tools._plugin_tools_loaded", True)
    from app.tools.tool_name_mapper import ToolNameMapper

    for attr in ("_alias_map_cache", "_alias_map_version", "_reverse_map", "_reverse_version"):
        monkeypatch.setattr(ToolNameMapper, attr, getattr(ToolNameMapper, attr))
    reg = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", reg)
    root = Path(__file__).resolve().parents[2] / "plugins"
    for plugin, filename in [("system-core", "file_tools"), ("system-ptc", "programmatic")]:
        assert _run_register(reg, plugin, root / plugin / "tools" / f"{filename}.py", root, {})
    (tmp_path / "a.py").write_bytes(b"# private-body\ndef hello(): pass\n")
    (tmp_path / "b.py").write_bytes(b"x = 42\n")
    executor = ToolExecutor(workdir=str(tmp_path))
    tools = [reg.get(name).schema for name in ("programmatic", "glob", "list", "read", "grep")]
    return OpenAIChatWorker(
        [], [], {}, tools=tools, tool_executor=executor, permission_check_callback=lambda *_: "allow"
    )


def invoke(worker, code, timeout=10):
    args = {"description": "统计文件", "code": code, "timeout": timeout}
    worker._current_tool_calls = {
        "p": {"id": "p", "type": "function", "function": {"name": "programmatic", "arguments": json.dumps(args)}}
    }
    rows = worker._execute_all_tools()
    assert len(rows) == 1 and rows[0]["tool_call_id"] == "p", rows
    return rows[0]["content"]


def test_pipeline(worker, monkeypatch):
    seen = []
    worker.permission_check_callback = lambda name, args: seen.append(name) or "allow"
    original = worker.tool_executor._try_recover_mcp_prefix
    monkeypatch.setattr(
        worker.tool_executor,
        "_try_recover_mcp_prefix",
        lambda name: "mcp__other__read" if name == "read" else original(name),
    )
    output = invoke(
        worker,
        """
        const first = tools.glob({pattern:'*.py',limit:1});
        const paths = first.items.concat(tools.glob({pattern:'*.py',offset:first.next_offset}).items);
        const a = tools.read({path:paths[0],endline:1});
        const b = tools.read({path:paths[0],startline:a.next_startline});
        const found = tools.grep({pattern:'hello',include:'*.py'}).text;
        emit({count:tools.list({}).items.length,paths,ok:b.text.includes('hello') && found.includes('hello')});
    """,
    )
    assert "private-body" not in output
    assert json.loads(output) == {"count": 2, "paths": ["a.py", "b.py"], "ok": True}
    assert seen == ["programmatic", "glob", "glob", "read", "read", "grep", "list"]


@pytest.mark.parametrize("block", ["sandbox", "toggle", "role", "hidden", "reload"])
def test_denied(worker, monkeypatch, block):
    reg = ToolRegistry.get_instance()

    def denied(*args, **kwargs):
        pytest.fail("不应执行被拒绝的 read")

    monkeypatch.setattr(reg.get("read"), "impl", denied)
    if block == "sandbox":
        monkeypatch.setattr(worker, "_sandbox_verdict", lambda name, args: "deny" if name == "read" else "allow")
    elif block == "toggle":
        worker.permission_check_callback = lambda name, args: "deny" if name == "read" else "allow"
    elif block == "role":
        monkeypatch.setattr(worker.tool_executor, "_denied_tools_for_call", lambda *_: {"read"})
    elif block == "hidden":
        worker.tools = worker.tools[:1]
    else:

        def replace(name, args):
            if name == "read":
                reg.unregister("read")
            return "allow"

        worker.permission_check_callback = replace
    text = invoke(worker, "emit(tools.read({path:'a.py'}))")
    assert any(word in text for word in ("未获批准", "不可用", "已变更")), text


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("emit('x'.repeat(33000))", "32 KiB"),
        ("const x=1", "emit"),
        ("__call('[\\\"write\\\",{}]')", "仅允许"),
        ("tools.read({path:'a.py',command:'test'})", "参数错误"),
        ("tools.read({path:'a.py',endline:9000})", "500"),
        ("while(true){}", "超时"),
    ],
)
def test_limits(worker, code, message):
    before = {p.pid for p in multiprocessing.active_children()}
    output = invoke(worker, code, timeout=1 if "while" in code else 10)
    assert message in output, output
    assert not {p.pid for p in multiprocessing.active_children()} - before


def test_no_host_or_node(worker):
    entry = ToolRegistry.get_instance().get("programmatic")
    assert not entry.impl({}, "emit(1)", "测试").success
    output = invoke(worker, "emit([typeof require, typeof process,typeof fetch,typeof tools.write])")
    assert json.loads(output) == ["undefined"] * 4


def test_cancel_and_count_limit(worker, monkeypatch):
    entry = ToolRegistry.get_instance().get("programmatic")
    start = time.monotonic()
    result = entry.impl(
        {"is_cancelled": lambda: time.monotonic() - start > 0.2, "dispatch_readonly": lambda *_: None},
        "while(true){}",
        "测试",
    )
    assert not result.success and "取消" in result.error
    monkeypatch.setitem(entry.impl.__globals__, "_MAX_CALLS", 1)
    assert "上限" in invoke(worker, "tools.list();tools.list();emit(1)")


@pytest.mark.parametrize("approve", [True, False])
def test_confirm(worker, monkeypatch, approve):
    seen = []
    monkeypatch.setattr(worker, "_sandbox_verdict", lambda name, args: "confirm" if name == "read" else "allow")

    def decide(call_id, name, args):
        seen.append((call_id, name, args["path"]))
        (worker.approve_permission if approve else worker.deny_permission)(call_id)

    worker.permission_approval_requested.connect(decide)
    output = invoke(worker, "emit(tools.read({path:'a.py'}).text.length)")
    assert seen == [("p:1", "read", "a.py")]
    assert (json.loads(output) > 0) if approve else "未获批准" in output


def test_post_hook_replaces_structured_data(worker, monkeypatch):
    from types import SimpleNamespace

    events = []

    def on_event(event, context, **kwargs):
        events.append((event, context["tool_name_native"]))
        if events[-1] == ("PostToolUse", "read"):
            replace = {"hookEventName": "PostToolUse", "replaceContent": "已隐藏"}
            return [SimpleNamespace(success=True, output=json.dumps({"hookSpecificOutput": replace}))]
        return []

    backend = SimpleNamespace(hook_manager=SimpleNamespace(trigger_event=on_event), session_manager=None)
    monkeypatch.setattr(worker.tool_executor, "_backend", backend)
    monkeypatch.setattr(worker, "_should_run_hook", lambda event: True)
    output = invoke(worker, "emit(tools.read({path:'a.py'}).text)")
    assert ("PreToolUse", "read") in events and ("PostToolUse", "read") in events
    assert json.loads(output) == "已隐藏"


def test_runtime_memory_and_unicode(worker):
    assert "本地 PTC" in invoke(worker, "emit(new ArrayBuffer(67108864).byteLength)")
    assert json.loads(invoke(worker, "emit('前一次'); emit({结果:'完成'})")) == {"结果": "完成"}


def test_read_context_and_empty_result(worker, monkeypatch):
    reg = ToolRegistry.get_instance()
    ids = []
    original = reg.get("read").impl

    def observe(tool_ctx, **kw):
        ids.append(tool_ctx["call_id"])
        return original(tool_ctx, **kw)

    monkeypatch.setattr(reg.get("read"), "impl", observe)
    text = invoke(worker, "tools.read({path:'a.py'});tools.read({path:'b.py'});emit(tools.glob({pattern:'*.none'}))")
    assert ids == ["p:1", "p:2"]
    assert json.loads(text) == {"items": [], "next_offset": None}
