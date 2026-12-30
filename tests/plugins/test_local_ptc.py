"""真实插件加载、Worker 审批、ToolExecutor、QuickJS 进程与结果隔离。"""

import json
import multiprocessing
import sys
import time
from pathlib import Path

import pytest

from plugins.tool_runtime.execution.tool_executor import ToolExecutor
from plugins.conversation_engine.core.workers.model_exchange import ModelExchange
from tests.runtime_probe import call_payload
from plugins.tool_runtime.loaders.plugin_tool_loader import _run_register
from plugins.tool_runtime.toolkit.registry import ToolRegistry


@pytest.fixture
def worker(tmp_path, monkeypatch):
    # 本夹具只装两组真实工具，不让别名查询启动全局 watcher 并污染后续测试。
    monkeypatch.setattr("plugins.tool_runtime.toolkit._plugin_tools_loaded", True)
    from plugins.tool_runtime.toolkit.tool_name_mapper import ToolNameMapper

    monkeypatch.setattr(ToolNameMapper, "_alias_snapshot", None)
    reg = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", reg)
    root = Path(__file__).resolve().parents[2] / "plugins"
    for plugin, filename in [("system-core", "file_tools"), ("system-ptc", "programmatic")]:
        assert _run_register(reg, plugin, root / plugin / "tools" / f"{filename}.py", root, {})
    (tmp_path / "a.py").write_bytes(b"# private-body\ndef hello(): pass\n")
    (tmp_path / "b.py").write_bytes(b"x = 42\n")
    executor = ToolExecutor(workdir=str(tmp_path))
    tools = [reg.get(name).schema for name in ("programmatic", "glob", "list", "read", "grep")]
    cleanup = reg.get("programmatic").impl.__globals__["_close_launcher"]
    yield ModelExchange(
        [], [], {}, tools=tools, tool_executor=executor, permission_check_callback=lambda *_: "allow"
    )
    cleanup()


def invoke(worker, code, timeout=10):
    args = {"description": "统计文件", "code": code, "timeout": timeout}
    worker._current_tool_calls = {
        "p": {"id": "p", "type": "function", "function": {"name": "programmatic", "arguments": json.dumps(args)}}
    }
    rows = [call_payload(worker)]
    assert len(rows) == 1 and rows[0]["tool_call_id"] == "p", rows
    return rows[0]["content"]


def test_search_then_read_without_parsing_display_text(worker):
    output = invoke(
        worker,
        """
        const found = tools.grep({pattern:'^def hello',include:'*.py',files_only:true});
        if (found.truncated) throw Error('incomplete');
        const rows = await tools.batch('read',found.items.map(path=>({path,startline:2})));
        const small = tools.grep({pattern:'=',files_only:true,max_matches:1});
        return [found.items, rows.map(r=>r.ok?r.text:r.error), small.items, small.truncated];
        """,
    )
    assert json.loads(output) == [["a.py"], ["def hello(): pass"], ["b.py"], False]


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
    output = invoke(worker, "emit([typeof require, typeof process,typeof fetch,typeof tools.then])")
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


def test_hook_block_is_recoverable(worker, monkeypatch):
    from types import SimpleNamespace

    from plugins.conversation_engine.core.hooks.hook_manager import HookDecision

    def block(event, context, **kwargs):
        if event == "PreToolUse" and context["tool_name_native"] == "read":
            return [
                SimpleNamespace(decision=HookDecision.BLOCK, success=True, output="hook denied", add_to_context=False)
            ]
        return []

    backend = SimpleNamespace(hook_manager=SimpleNamespace(trigger_event=block), session_manager=None)
    monkeypatch.setattr(worker.tool_executor, "_backend", backend)
    monkeypatch.setattr(worker, "_should_run_hook", lambda event: True)
    output = invoke(
        worker,
        "const r=tools.call('read',{path:'a.py'});emit([r.ok,r.error.includes('hook denied'),tools.list({}).items.length>0])",
    )
    assert json.loads(output) == [False, True, True], output


def test_runtime_memory_and_unicode(worker):
    assert "本地 PTC" in invoke(worker, "emit(new ArrayBuffer(67108864).byteLength)")
    assert json.loads(invoke(worker, "emit('前一次'); emit({结果:'完成'})")) == ["前一次", {"结果": "完成"}]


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


def expose(worker, *names):
    reg = ToolRegistry.get_instance()
    worker.tools.extend(reg.get(name).schema for name in names)


def load_tools(plugin, filename):
    reg = ToolRegistry.get_instance()
    root = Path(__file__).resolve().parents[2] / "plugins"
    assert _run_register(reg, plugin, root / plugin / "tools" / f"{filename}.py", root, {})


def test_edit_parameters_are_required_before_dispatch_and_empty_means_delete(worker, tmp_path):
    expose(worker, "edit", "multi_edit")
    native = ToolRegistry.get_instance().get("edit")
    batch = ToolRegistry.get_instance().get("multi_edit")
    assert native and batch
    short = native.schema["function"]["parameters"]
    assert set(short["required"]) == {"path", "oldString", "newString", "description"}
    assert "edits" not in short["properties"]
    assert set(batch.schema["function"]["parameters"]["required"]) == {"path", "edits", "description"}
    args = {"path": "b.py", "description": "修订"}
    result = worker.tool_executor.execute("edit", args)
    assert not result.success and "oldString" in result.error and "newString" in result.error
    result = worker.tool_executor.execute("edit", dict(args, oldString="missing", newString=""))
    assert not result.success and "newString" not in result.error
    output = invoke(
        worker,
        """
        const args = {path:'b.py', description:'修订'};
        tools.read({path:args.path});
        const invalid = tools.call('edit',{...args,oldString:'42'});
        const empty = tools.call('multi_edit',{...args,edits:[]});
        const deletion = tools.call('edit',{...args,oldString:'2',newString:''});
        return [invalid.ok,invalid.error.includes('newString'),empty.ok,deletion.ok];
        """,
    )
    assert json.loads(output) == [False, True, False, True]
    assert (tmp_path / "b.py").read_bytes() == b"x = 4\n"


@pytest.mark.parametrize("legacy", [False, True])
def test_multiedit_and_previous_transaction_formats(worker, tmp_path, legacy):
    expose(worker, "edit", "multi_edit")
    output = invoke(
        worker,
        """
        const args = {path:'b.py', description:'修订'};
        const tool = LEGACY ? 'edit' : 'multi_edit';
        tools.read({path:args.path});
        const batch = tools.call(tool,{...args,edits:[{start_line:1,text:'x = 5'}]});
        const error = tools.call('edit',{...args,oldString:'77',newString:'6'});
        const corrections = [{id:1,oldString:'5',newString:'6'}];
        const resumed = tools.call(tool,{...args,resume:error.data.transaction,
            ...(LEGACY ? {corrections} : {edits:corrections})});
        const alias = tools.call('edit',{...args,old_string:'6',new_string:'7'});
        return [batch.ok||batch.error,error.ok,resumed.ok||resumed.error,alias.ok||alias.error];
        """.replace("LEGACY", "true" if legacy else "false"),
    )
    assert json.loads(output) == [True, False, True, True], output
    assert (tmp_path / "b.py").read_bytes() == b"x = 7\n"


def test_dynamic_write_edit_read(worker, tmp_path):
    expose(worker, "write", "edit")
    seen = []
    worker.permission_check_callback = lambda name, args: seen.append(name) or "allow"
    out = invoke(
        worker,
        """
        tools.write({path:'new.txt',content:'abc',description:'新建'});
        const file = tools.read({path:'new.txt'});
        const change = tools.schema('edit').parameters.required.includes('ref')
            ? {ref:file.ref, edits:[{action:'replace',start_line:1,end_line:1,text:'xyz'}]}
            : {oldString:file.text,newString:'xyz'};
        tools.call('edit',{path:'new.txt',...change,description:'改写'});
        emit([tools.names().includes('write'),tools.schema('edit').name,tools.read({path:'new.txt'}).text]);
    """,
    )
    assert not out.startswith("[Error]"), out
    assert json.loads(out) == [True, "edit", "xyz"]
    assert seen == ["programmatic", "write", "read", "edit", "read"]
    assert (tmp_path / "new.txt").read_bytes() == b"xyz"


def test_forwarded_plugin(worker):
    from plugins.tool_runtime.toolkit.result import ToolResult

    load_tools("assistant_hub", "tool_search_tools")
    expose(worker, "tool_execute")
    reg = ToolRegistry.get_instance()
    schema = {"type": "function", "function": {"name": "sample-x", "parameters": {"type": "object", "properties": {}}}}
    reg.register(
        "sample-x",
        schema,
        impl=lambda **kw: ToolResult(True, content="ok", data={"answer": 42}),
        danger="safe",
        source="plugin:sample",
    )
    seen = []
    worker.permission_check_callback = lambda name, args: seen.append(name) or "allow"
    output = invoke(worker, "emit(tools['sample-x']().data.answer)")
    assert output == "42", output
    assert seen == ["programmatic", "tool_execute", "sample-x"]


@pytest.mark.parametrize("target", ["tool_execute", "write"])
def test_denied_forward(worker, tmp_path, target):
    load_tools("assistant_hub", "tool_search_tools")
    expose(worker, "tool_execute")
    worker.permission_check_callback = lambda name, args: "deny" if name == target else "allow"
    out = invoke(worker, "tools.write({path:'blocked',content:'x',description:'测试'});emit(1)")
    assert "未获批准" in out and not (tmp_path / "blocked").exists()


def test_question_then_tool(worker):
    load_tools("system-question", "question_tools")
    expose(worker, "question")
    seen = []

    def answer(call_id, questions, extra):
        seen.append(call_id)
        worker.provide_answer("a.py")

    worker.question_asked.connect(answer)
    output = invoke(
        worker,
        "const q=tools.question({questions:[{question:'哪个文件？'}]});emit(tools.read({path:q.text}).text.includes('hello'))",
    )
    assert output == "true" and seen == ["p:1"]
    assert worker._question_pending is None and worker._pending_answer is None


def test_recursion_forward(worker):
    load_tools("assistant_hub", "tool_search_tools")
    expose(worker, "tool_execute")
    for code in ["tools.programmatic({})", "tools.tool_execute({tool_name:'programmatic',arguments:{}})"]:
        assert "不可用" in invoke(worker, code + ";emit(1)")


def test_real_terminal(worker):
    load_tools("system-core", "terminal_tools")
    expose(worker, "bash")
    out = invoke(
        worker,
        "emit(tools.bash({command:'echo ptc-smoke',description:'验证终端',timeout:5}).text.includes('ptc-smoke'))",
    )
    assert out == "true", out


@pytest.mark.parametrize("mode", ["normal", "replace", "deny", "offline"])
def test_mcp_nested(worker, monkeypatch, mode):
    import asyncio
    import threading
    from types import SimpleNamespace
    from concurrent.futures import Future
    from plugins.tool_runtime.toolkit.mcp_tools import MCPClientManager

    calls = []

    async def call_tool(name, args):
        calls.append((name, args))
        return SimpleNamespace(isError=False, content=[{"type": "text", "text": "收到"}])

    def submit(task):
        f = Future()

        async def run():
            f.set_result(await task())

        asyncio.create_task(run())
        return f

    mgr = MCPClientManager.__new__(MCPClientManager)
    mgr._lock = threading.Lock()
    mgr._connected = True
    mgr._ephemeral = {"demo"}
    mgr._run_async = lambda coro, timeout: asyncio.run(coro)
    tool = SimpleNamespace(
        name="read", description="样例", inputSchema={"type": "object", "properties": {"key": {"type": "string"}}}
    )
    conn = SimpleNamespace(
        name="demo", tools=[tool], session=SimpleNamespace(call_tool=call_tool), enabled=False, submit_call=submit
    )
    mgr._connections = {"demo": conn}
    monkeypatch.setattr(worker.tool_executor._builtin_tools, "_mcp_manager", mgr)
    load_tools("assistant_hub", "tool_search_tools")
    expose(worker, "tool_execute")
    if mode == "deny":
        monkeypatch.setattr(worker.tool_executor, "_denied_tools_for_call", lambda *_: {"mcp"})
    if mode == "offline":
        mgr._ephemeral.clear()

    def approve(name, args):
        if mode == "replace" and name == "mcp__demo__read":
            conn.session = SimpleNamespace(call_tool=call_tool)
        return "allow"

    worker.permission_check_callback = approve
    out = invoke(
        worker,
        "const name='mcp__demo__read';emit([tools.names().filter(n=>n.startsWith('mcp__')),tools.schema(name).name,tools.call(name,{key:'x'}).text])",
    )
    if mode == "normal":
        assert not out.startswith("[Error]"), out
        assert json.loads(out) == [["mcp__demo__read"], "mcp__demo__read", "收到"]
        assert calls == [("read", {"key": "x"})]
    else:
        assert not calls and ("不可用" in out or "已变更" in out), out


def test_readonly_mode_cannot_forward_write(worker, tmp_path):
    load_tools("assistant_hub", "tool_search_tools")
    expose(worker, "tool_execute")
    approvals = []
    worker.permission_check_callback = lambda name, args: approvals.append(name) or "allow"
    ToolRegistry.get_instance().register_schema_filter(
        "readonly", lambda schemas, ctx: [s for s in schemas if s["function"]["name"] != "write"]
    )
    assert invoke(worker, "emit(tools.names().includes('write'))") == "false"
    assert "不可用" in invoke(
        worker,
        "tools.tool_execute({tool_name:'write',arguments:{path:'blocked',content:'x',description:'测试'}});emit(1)",
    )
    assert approvals == ["programmatic", "programmatic"]
    assert not (tmp_path / "blocked").exists()


def test_forwarded_bounds(worker):
    load_tools("assistant_hub", "tool_search_tools")
    expose(worker, "tool_execute")
    out = invoke(worker, "tools.tool_execute({tool_name:'read',arguments:{path:'a.py',endline:7000}});emit(1)")
    assert "500" in out


def test_session_cache_does_not_override_deny(worker, tmp_path):
    expose(worker, "write")
    worker.set_session_permission_cache("write", True)
    worker.permission_check_callback = lambda name, args: "deny" if name == "write" else "allow"
    assert "未获批准" in invoke(worker, "tools.write({path:'blocked',content:'x',description:'拒绝'});emit(1)")
    assert not (tmp_path / "blocked").exists()


def test_registered_after_snapshot(worker):
    load_tools("assistant_hub", "tool_search_tools")
    expose(worker, "tool_execute")
    load_tools("system-core", "task_tools")
    assert (
        invoke(worker, "emit(tools.names().includes('todoread') && tools.schema('todoread').name==='todoread')")
        == "true"
    )


def test_team_and_child_only(worker):
    load_tools("assistant_hub", "tool_search_tools")
    expose(worker, "tool_execute")
    reg = ToolRegistry.get_instance()
    for name in ("send_parent", "team_only_test"):
        reg.register(
            name,
            {"type": "function", "function": {"name": name}},
            impl=lambda **kw: "ok",
            danger="safe",
            team_only=name == "team_only_test",
        )
    assert invoke(worker, "emit(tools.names().filter(n=>['send_parent','team_only_test'].includes(n)))") == "[]"
    assert "不可用" in invoke(worker, "tools.send_parent({});emit(1)")


def test_legacy_host(worker):
    entry = ToolRegistry.get_instance().get("programmatic")
    ctx = {"is_cancelled": lambda: False, "dispatch_readonly": lambda *_: {"text": "ok"}}
    assert entry.impl(ctx, "emit(tools.read({path:'x'}).text)", "测试").content == '"ok"'
    assert not entry.impl(ctx, "tools.write({});emit(1)", "测试").success


def test_recoverable_call(worker):
    output = invoke(
        worker,
        """
        const miss=tools.call('read',{path:'absent'});
        const bad=tools.call('read',{path:'a.py',endline:502});
        const unknown=tools.call('not_registered');
        let caught=false;
        try { tools.require('read',{path:'absent'}); } catch (e) { caught=!!e.message; }
        const ok=tools.call('read',{path:'b.py'});
        emit([miss.ok,!!miss.error,bad.ok,unknown.ok,caught,ok.ok,ok.data.text,ok.text]);
    """,
    )
    assert json.loads(output) == [False, True, False, False, True, True, "x = 42", "x = 42"], output


def test_fail_closed_and_separate_budgets(worker, monkeypatch):
    g = ToolRegistry.get_instance().get("programmatic").impl.__globals__
    monkeypatch.setitem(g, "_MAX_CALLS", 1)
    assert invoke(worker, "tools.names();tools.schema('read');emit(tools.read({path:'b.py'}).text)") == '"x = 42"'
    assert "上限" in invoke(worker, "tools.call('read',{path:'missing'});try{tools.list()}catch{}emit('oops')")
    monkeypatch.setitem(g, "_MAX_QUERIES", 1)
    assert "上限" in invoke(worker, "tools.names();tools.schema('read');emit(1)")
    worker.permission_check_callback = lambda n, a: "deny" if n == "read" else "allow"
    assert "未获批准" in invoke(worker, "try{tools.call('read',{path:'b.py'})}catch{}emit('oops')")


def test_parallel_overlap_order_and_errors(worker, monkeypatch):
    import threading

    barrier = threading.Barrier(2, timeout=3)
    entry = ToolRegistry.get_instance().get("read")
    original = entry.impl

    def observed(tool_ctx, **kw):
        if kw["path"] in ("a.py", "b.py"):
            barrier.wait()
        return original(tool_ctx, **kw)

    monkeypatch.setattr(entry, "impl", observed)
    output = invoke(
        worker,
        """
        const r=parallel(['b.py','missing','a.py'].map(path=>()=>tools.read({path})));
        emit([r[0].text,r[1].ok,r[2].text.includes('hello')]);
    """,
    )
    assert json.loads(output) == ["x = 42", False, True], output


def test_parallel_rejects_writes_and_over_budget(worker, tmp_path, monkeypatch):
    expose(worker, "write")
    code = "parallel([()=>tools.write({path:'bad.txt',content:'x',description:'测试'})]);emit(1)"
    assert "并行" in invoke(worker, code)
    assert not (tmp_path / "bad.txt").exists()
    monkeypatch.setitem(ToolRegistry.get_instance().get("programmatic").impl.__globals__, "_MAX_CALLS", 1)
    assert "上限" in invoke(worker, "tools.parallel([{name:'list'},{name:'list'}]);emit(1)")


def test_hidden_manifests_and_worktree_search(worker, tmp_path):
    for name in [
        "plugins/a/.drifox-plugin/plugin.json",
        ".worktrees/w/test.py",
        ".other/d.txt",
        ".drifox/private.txt",
        ".git/data.txt",
    ]:
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"ptc-marker")
    output = invoke(
        worker,
        """
        const manifests=tools.glob({pattern:'plugins/*/.drifox-plugin/plugin.json'}).items;
        const hidden=tools.glob({pattern:'**/*.txt',include_hidden:true}).items;
        const query={pattern:'ptc-marker',include:'*.py'};
        emit([manifests,hidden,tools.grep(query).text.includes('test.py'),tools.grep({...query,path:'.worktrees'}).text.includes('test.py')]);
    """,
    )
    assert json.loads(output) == [["plugins/a/.drifox-plugin/plugin.json"], [".other/d.txt"], False, True], output


def test_helpers_and_budget(worker, tmp_path):
    (tmp_path / "long.txt").write_text("".join(f"L{i}\n" for i in range(1, 1201)), encoding="utf-8")
    for i in range(3):
        (tmp_path / f"p{i}.txt").write_text(str(i), encoding="utf-8")
    output = invoke(
        worker,
        """
        const all = tools.readAll({path:'long.txt', maxLines:500});
        const page = tools.read({path:'long.txt', startline:1, endline:500});
        const glob = tools.globAll({pattern:'*.txt', limit:2, total:10});
        const budget = tools.budget();
        emit({lines:all.lines, truncated:all.truncated, next:all.next_startline, pageNext:page.next_startline,
              globCount:glob.items.length, globTruncated:glob.truncated, remaining:budget.remaining_calls, ms:budget.remaining_ms > 0});
    """,
    )
    data = json.loads(output)
    assert data["lines"] == 500 and data["truncated"] is True and data["next"] == 501, output
    assert data["globCount"] == 4 and data["globTruncated"] is False, output
    assert isinstance(data["remaining"], int) and data["ms"] is True, output


def test_read_all_resizes_oversize_pages_without_dropping_rows(worker, tmp_path):
    lines = [f"{i}:" + "中" * 1000 for i in range(600)]
    (tmp_path / "wide.txt").write_bytes("\n".join(lines).encode())
    calls = []
    worker.permission_check_callback = lambda name, args: calls.append((name, args.copy())) or "allow"
    output = invoke(
        worker,
        """
        const r = tools.readAll({path:'wide.txt'});
        return [r.count,r.truncated,r.error,r.value.split('\\n').every((s,i)=>s===i+':'+'中'.repeat(1000))];
    """,
    )
    assert json.loads(output) == [600, False, None, True]
    assert [a["startline"] for n, a in calls if n == "read"] == [1, 1, 251, 501]
    calls.clear()
    (tmp_path / "single.txt").write_bytes(b"x" * (1024 * 1024))
    output = invoke(worker, "return tools.readAll({path:'single.txt'})")
    page = json.loads(output)
    assert page["truncated"] and page["error"]["code"] == "result_too_large" and page["next"] == 1
    assert [n for n, _ in calls] == ["programmatic", "read"]


def test_glob_all_scan_limit_is_not_eof(worker, tmp_path):
    for i in range(8):
        (tmp_path / f"part{i}.txt").write_bytes(b"ok")
    output = invoke(
        worker,
        """
        const partial = tools.globAll({pattern:'*.txt',limit:2,max_entries:5});
        const full = tools.globAll({pattern:'*.txt',limit:2});
        const list = tools.listAll({limit:3});
        return {partial,full,list};
    """,
    )
    result = json.loads(output)
    partial = result["partial"]
    assert partial["truncated"] and partial["error"]["code"] == "scan_limit"
    assert partial["next"] is None
    # 扫描预算先于排序生效，文件系统枚举顺序不一定是完整排序的前缀。
    assert 3 <= partial["count"] <= 5
    assert len(set(partial["value"])) == partial["count"]
    assert set(partial["value"]) < set(result["full"]["value"])
    for key, count in (("full", 8), ("list", 10)):
        page = result[key]
        assert page["count"] == len(set(page["value"])) == count
        assert not page["truncated"] and page["error"] is None and page["next"] is None


def test_error_location_and_last_emit(worker):
    out = invoke(worker, "const a = null;\nconst b = a.missing;\nemit({step:1});\n")
    assert "第 2 行" in out and "a.missing" in out, out
    out = invoke(worker, "emit({done:1});\nnull.x;")
    assert "第 2 行" in out and "失败前最后一次 emit" in out and '{"done":1}' in out, out


def _invoke_programmatic(worker, payload):
    worker._current_tool_calls = {
        "p": {"id": "p", "type": "function", "function": {"name": "programmatic", "arguments": json.dumps(payload)}}
    }
    rows = [call_payload(worker)]
    assert len(rows) == 1 and rows[0]["tool_call_id"] == "p", rows
    return rows[0]["content"]


def test_script_file_reuse_and_args(worker, tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "count.js").write_text(
        "const files = tools.glob({pattern: '*.py'}).items;\n"
        "emit({files: files.length, tag: args.tag ?? null, doubled: (args.n || 0) * 2});\n",
        encoding="utf-8",
    )
    out = _invoke_programmatic(
        worker,
        {
            "description": "复用保存的脚本",
            "script": "scripts/count.js",
            "args": {"tag": "x", "n": 4},
        },
    )
    assert json.loads(out) == {"files": 2, "tag": "x", "doubled": 8}, out
    absolute = _invoke_programmatic(
        worker,
        {
            "description": "绝对路径脚本",
            "script": str(scripts / "count.js"),
        },
    )
    assert json.loads(absolute) == {"files": 2, "tag": None, "doubled": 0}, absolute
    inline = _invoke_programmatic(
        worker, {"description": "内联脚本读 args", "code": "emit(args.v + 1)", "args": {"v": 41}}
    )
    assert json.loads(inline) == 42, inline
    missing = _invoke_programmatic(worker, {"description": "找不到脚本", "script": "scripts/none.js"})
    assert "读取脚本失败" in missing, missing
    both = _invoke_programmatic(worker, {"description": "二选一", "script": "scripts/count.js", "code": "emit(1)"})
    assert "二选一" in both, both
    neither = _invoke_programmatic(worker, {"description": "二选一"})
    assert "二选一" in neither, neither
    bad_args = _invoke_programmatic(worker, {"description": "参数类型", "code": "emit(1)", "args": [1]})
    assert "args" in bad_args, bad_args


def test_visual_delivery_returns_verified_references_and_keeps_panel(worker, tmp_path):
    load_tools("artifacts-manager", "show_artifacts")
    expose(worker, "show_artifacts")
    (tmp_path / "画面.png").write_bytes(b"fixture")
    (tmp_path / "回放.mp4").write_bytes(b"fixture")
    results = []
    worker.tool_result_received.connect(lambda *args: results.append(args[-1]))
    content = invoke(
        worker,
        """
        const items = ['画面.png','回放.mp4','missing.png'].map(path => ({path, description:'预览'}));
        return tools.show_artifacts({items}).text;
        """,
    )
    text = json.loads(content)
    assert f"![预览]({tmp_path.as_posix()}/画面.png)" in text
    assert f"[播放视频]({tmp_path.as_posix()}/回放.mp4)" in text
    assert text.count("![") == 1
    assert [Path(item["path"]).name for item in results[-1].artifacts] == ["画面.png", "回放.mp4"]


def test_artifact_and_output_budget(worker, tmp_path):
    (tmp_path / "deliver.txt").write_text("hello", encoding="utf-8")
    worker._current_tool_calls = {
        "p": {
            "id": "p",
            "type": "function",
            "function": {
                "name": "programmatic",
                "arguments": json.dumps(
                    {
                        "description": "交付成果",
                        "code": "artifact('deliver.txt', '说明'); artifact('missing.txt', '不存在'); emit(1)",
                    }
                ),
            },
        }
    }
    rows = [call_payload(worker)]
    assert len(rows) == 1 and json.loads(rows[0]["content"]) == 1, rows
    artifacts = rows[0]["artifacts"]
    assert len(artifacts) == 1 and artifacts[0]["path"].endswith("deliver.txt"), artifacts
    assert artifacts[0]["description"] == "说明" and artifacts[0]["size"] == 5, artifacts

    truncated = invoke(worker, "emit('x'.repeat(33000))")
    assert "输出截断" in truncated and "32 KiB" in truncated, truncated[:200]
    assert len(truncated.encode()) <= 32 * 1024, len(truncated.encode())
    bigger = invoke(worker, "// timeout_ms: 20000, max_output_tokens: 12000\nemit('x'.repeat(40000))")
    assert json.loads(bigger) == "x" * 40000, len(bigger)
    expect = json.loads(
        invoke(worker, "emit({ok: tools.call('read',{path:'b.py'}).data.text, plain: tools.read({path:'b.py'}).text})")
    )
    assert expect == {"ok": "x = 42", "plain": "x = 42"}, expect


def test_defer_overlap_and_write_order(worker, monkeypatch):
    import threading

    expose(worker, "write")
    barrier = threading.Barrier(3, timeout=3)
    entry = ToolRegistry.get_instance().get("read")
    original = entry.impl

    def observed(tool_ctx, **kw):
        if kw.get("endline") == 1:
            barrier.wait()
        return original(tool_ctx, **kw)

    monkeypatch.setattr(entry, "impl", observed)
    output = invoke(
        worker,
        """
        const rows = await Promise.all([
            ...['b.py','a.py','b.py'].map(path => tools.defer('read',{path,endline:1})),
            tools.defer('write',{path:'b.py',content:'changed',description:'修改'}),
            tools.defer('read',{path:'b.py'})
        ]);
        emit([rows[0].text, rows[1].text, rows[2].text, rows[4].text]);
        """,
    )
    assert json.loads(output) == ["x = 42", "# private-body", "x = 42", "changed"], output


def test_large_write_edit_and_oversize_batch(worker, tmp_path):
    expose(worker, "write", "edit")
    output = invoke(
        worker,
        """
        const path = 'large.txt', description = '写入长文本';
        const content = 'x'.repeat(20000);
        tools.write({path, description, content});
        const file = tools.read({path});
        const replacement = '中'.repeat(20000);
        const change = tools.schema('edit').parameters.required.includes('ref')
            ? {ref:file.ref, edits:[{action:'replace',start_line:1,end_line:1,text:replacement}]}
            : {oldString:content, newString:replacement};
        tools.edit({path, description, ...change});
        const big = {path, description, content:'中'.repeat(700000)};
        const err = tools.call('write', big);
        let caught, rejected;
        try { tools.write(big); } catch(e) { caught = e.code; }
        try { await tools.defer('write',big); } catch(e) { rejected = e.code; }
        emit([err.code, err.error.includes('2 MiB'), caught, rejected, tools.budget().calls]);
        """,
    )
    code = "request_too_large"
    assert json.loads(output) == [code, True, code, code, 3], output
    assert (tmp_path / "large.txt").read_text() == "中" * 20000


def test_defer_todos_and_artifact_alias(worker):
    load_tools("system-core", "task_tools")
    expose(worker, "todowrite", "todoread")
    results = []
    worker.tool_result_received.connect(lambda *args: results.append(args[-1]))
    output = invoke(
        worker,
        """
        tools.artifact('a.py','源码');
        tools.artifact({path:'b.py',description:'示例'});
        tools.todowrite({todos:[{content:'done',status:'completed'}]});
        const cleared = await tools.defer('todowrite',{todos:[]});
        emit([cleared.todos,tools.todoread().todos,tools.call('todowrite',{}).ok]);
        """,
    )
    assert json.loads(output) == [[], [], False], output
    todo_keys = [k for k in worker.tool_executor._window_state if str(k).startswith("todo")]
    assert all(not worker.tool_executor.window_state_get(k) for k in todo_keys)
    assert results[-1].to_dict()["todos"] == []
    assert [item["description"] for item in results[-1].artifacts] == ["源码", "示例"]


def test_truncated_object_and_emit_append(worker):
    results = []
    worker.tool_result_received.connect(lambda *args: results.append(args[-1]))
    output = invoke(worker, r"""text('first'); emit({s:'中🙂"\n'.repeat(9000)})""")
    info = json.loads(output)
    assert info["truncated"] and info["preview"].startswith('["first",{"s":"中🙂')
    assert len(output.encode()) <= info["limit_bytes"] == 32768 < info["original_bytes"]
    assert results[-1].data["emits"] == 2 and "warning" not in results[-1].data


@pytest.mark.parametrize(
    ("body", "reason"),
    [("while(true){}", "超时"), ("tools.list();tools.list()", "上限"), ("tools.call('programmatic')", "不可用")],
)
def test_parent_stop_preserves_progress(worker, monkeypatch, body, reason):
    monkeypatch.setitem(ToolRegistry.get_instance().get("programmatic").impl.__globals__, "_MAX_CALLS", 1)
    output = invoke(worker, "emit({done:1}); try {" + body + "} catch {} emit('continued')", timeout=1)
    assert reason in output and '{"done":1}' in output and "continued" not in output, output


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")
def test_shell_capture_and_exit(worker):
    load_tools("system-core", "terminal_tools")
    expose(worker, "bash")
    output = invoke(
        worker,
        """
        const description = '测试输出';
        const lines = tools.bash({command:'for i in {1..120}; do echo $i; done', description});
        const failed = tools.call('bash', {command:'echo hello; exit 7', description});
        const exit = tools.call('bash', {command:'exit 3', description});
        emit([lines.text.endsWith('119\\n120'),failed.ok,failed.text,failed.data.exit_code,exit.data.exit_code]);
        """,
    )
    assert json.loads(output) == [True, False, "hello", 7, 3], output


def test_pending_budget_and_defer_rejection(worker, monkeypatch):
    monkeypatch.setitem(ToolRegistry.get_instance().get("programmatic").impl.__globals__, "_MAX_CALLS", 2)
    output = invoke(
        worker,
        """
        const first = tools.defer('list');
        const {remaining_calls, pending_calls} = tools.budget();
        const second = remaining_calls ? tools.defer('read',{path:'missing'}) : null;
        const rows = await Promise.allSettled([first, second]);
        emit([remaining_calls,pending_calls,rows[0].value.ok,rows[1].reason.code,tools.budget().remaining_calls]);
        """,
    )
    assert json.loads(output) == [1, 1, True, "tool_error", 0], output


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("emit('started');await new Promise(()=>{})", "Promise"),
        ("emit('started');throw ''", "脚本错误"),
        ("tools.defer('read',{path:'missing'});emit('done')", "await"),
        ("tools.defer('read',{path:'missing'}).then(r=>r.text);await sleep(5);emit('done')", "missing"),
        ("tools.defer('write',{path:'bad',content:'x',description:'测试'});emit('done')", "await"),
    ],
)
def test_runtime_incomplete_is_failure(worker, tmp_path, code, message):
    expose(worker, "write")
    out = invoke(worker, code)
    assert out.startswith("[Error]") and message in out, out
    assert not (tmp_path / "bad").exists()


def test_runtime_timer_race_and_caught_rejection(worker):
    out = invoke(
        worker,
        """
        const fast = await Promise.race([sleep(5000).then(()=>1),sleep(5).then(()=>2)]);
        const missing = await tools.defer('read',{path:'missing'}).catch(e=>e.code);
        let caught;
        try { await tools.defer('read',{path:'missing'}); } catch(e) { caught=e.code; }
        return [fast,missing,caught];
    """,
        timeout=2,
    )
    assert json.loads(out) == [2, "tool_error", "tool_error"], out


def test_sleep_not_blocked_by_deferred_tool(worker, monkeypatch):
    import threading

    entry = ToolRegistry.get_instance().get("read")
    original = entry.impl

    def slow(tool_ctx, **kw):
        if kw["path"] == "a.py":
            threading.Event().wait(0.3)
        return original(tool_ctx, **kw)

    monkeypatch.setattr(entry, "impl", slow)
    out = invoke(
        worker,
        """
        const started = Date.now();
        let sleptAt = null;
        const timer = sleep(60).then(() => { sleptAt = Date.now() - started; });
        const read = await tools.defer('read', {path: 'a.py'});
        await timer;
        emit({sleptAt, text: read.text.slice(0, 14)});
        """,
        timeout=5,
    )
    data = json.loads(out)
    assert data["sleptAt"] < 250 and data["text"].startswith("# private-body"), out


def test_runtime_snapshot_arguments(worker, tmp_path):
    expose(worker, "write")
    out = invoke(
        worker,
        """
        const args={description:'测试快照',path:'one.txt',content:'one'};
        const first=tools.defer('write',args);
        args.path='two.txt'; args.content='two';
        await first; return tools.read({path:'one.txt'}).text;
    """,
    )
    assert out == '"one"', out
    assert not (tmp_path / "two.txt").exists()


@pytest.mark.parametrize("prefix", ["\n" * 500, "a\n" * 499 + "\n", "a\n" * 498 + "\n\n"])
def test_runtime_blank_pages(worker, tmp_path, prefix):
    (tmp_path / "lines").write_bytes((prefix + "end\n").encode())
    out = invoke(
        worker,
        """
        const a=tools.readAll({path:'lines',maxLines:500}), b=tools.readAll({path:'lines'});
        return [a.lines,a.truncated,a.next_startline,a.text,b.lines,b.text,b.truncated];
    """,
    )
    assert json.loads(out) == [500, True, 501, prefix[:-1], 501, prefix + "end", False], out


def test_runtime_output_once(worker, tmp_path):
    (tmp_path / "long").write_bytes(b"x" * 20000)
    out = invoke(
        worker,
        """
        const r=tools.call('read',{path:'long'});
        return {same:r.data.text===r.text, result:r};
    """,
    )
    assert len(out.encode()) < 21000
    data = json.loads(out)
    assert data["same"] and data["result"]["text"] == "x" * 20000 and data["result"]["ok"]


def test_runtime_discovery_filter(worker):
    expose(worker, "write")
    ToolRegistry.get_instance().register_schema_filter(
        "readonly", lambda schemas, ctx: [s for s in schemas if s["function"]["name"] != "write"]
    )
    out = invoke(worker, "return [tools.names().includes('write'), tools.search('write').some(x=>x.name==='write')]")
    assert json.loads(out) == [False, False], out


def test_nested_approval_respects_deadline(worker, monkeypatch):
    monkeypatch.setattr(worker, "_sandbox_verdict", lambda name, args: "confirm" if name == "read" else "allow")
    waiting = []
    worker.permission_approval_requested.connect(lambda cid, *_: waiting.append(cid))
    start = time.monotonic()
    output = invoke(worker, "return tools.read({path:'a.py'})", timeout=1)
    assert "超时" in output and time.monotonic() - start < 2.5
    assert waiting == ["p:1"] and worker._permission_pending is None and not worker._guard_exempt


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")
def test_nested_shell_respects_deadline(worker, tmp_path):
    load_tools("system-core", "terminal_tools")
    expose(worker, "bash")
    start = time.monotonic()
    output = invoke(worker, "return tools.bash({command:'sleep 4; echo late > late',description:'等待'})", timeout=1)
    assert "超时" in output and time.monotonic() - start < 2.5, output
    assert not (tmp_path / "late").exists()


def test_handled_control_failures_keep_partial_results(worker, tmp_path, monkeypatch):
    expose(worker, "write")
    output = invoke(
        worker,
        """
        const rows = parallel([()=>tools.read({path:'b.py'}),()=>tools.write({path:'bad.txt',content:'x',description:'测试'})]);
        return [rows[0].text,rows[1].code];
    """,
    )
    assert json.loads(output) == ["x = 42", "parallel_not_allowed"]
    assert not (tmp_path / "bad.txt").exists()
    plugin = ToolRegistry.get_instance().get("programmatic")
    assert plugin and plugin.impl
    monkeypatch.setitem(plugin.impl.__globals__, "_MAX_CALLS", 1)
    output = invoke(worker, "const first=tools.list();try{tools.list()}catch(e){emit([first.items.length,e.code])}")
    assert json.loads(output) == [2, "call_limit"]
    rows = json.loads(invoke(worker, "return tools.parallel([{name:'list'},{name:'list'}])"))
    assert rows[0]["ok"] and rows[1]["code"] == "call_limit" and rows[1]["skipped_count"] == 1


def test_script_search_ranks_coding_tasks_within_visible_scope(worker):
    out = invoke(
        worker,
        """
        return [tools.search('正则查找 TODO 注释')[0].name,
                tools.search('打开 src/main.py')[0].name,
                tools.search('新建配置文件').some(t=>t.name==='write')];
    """,
    )
    assert json.loads(out) == ["grep", "read", False]


def test_script_rejects_oversize_before_decoding(worker, tmp_path):
    entry = ToolRegistry.get_instance().get("programmatic")
    (tmp_path / "large.js").write_bytes(b"x" * 131072 + b"\xff")
    result = entry.impl({"workdir": str(tmp_path)}, script="large.js")
    assert not result.success and "128 KiB" in result.error


def test_nested_team_check_uses_calling_session(worker, monkeypatch):
    from plugins.tool_runtime.execution.nested_calls import NestedCalls

    registry = ToolRegistry.get_instance()
    parent = registry.get("programmatic")
    child = registry.get("read")
    monkeypatch.setattr(child, "team_only", True)
    monkeypatch.setattr(worker, "session_id", "background")
    monkeypatch.setattr(worker.tool_executor, "_check_team_member", lambda sid: sid == "background")
    calls = NestedCalls(worker, "p", parent)
    assert calls._allowed("read", child, {"read"}, set())
    assert not calls._allowed("read", child, set(), set())


@pytest.fixture
def local_runner(worker):
    impl = ToolRegistry.get_instance().get("programmatic").impl
    if not impl.__globals__["_can_preload"]():
        pytest.skip("当前平台仅支持 spawn")
    return impl


def _run_local(impl, code, **kwargs):
    ctx = {"is_cancelled": lambda: False, "dispatch_readonly": lambda *_: {"text": "ok"}}
    return impl(ctx, code, "独立脚本回归", **kwargs)


def test_multibyte_trace_and_progress(worker):
    impl = ToolRegistry.get_instance().get("programmatic").impl
    result = _run_local(impl, "emit('中🙂'); emit({v:tools.read({path:'b.py'}).text})")
    assert result.success and json.loads(result.content) == ["中🙂", {"v": "ok"}]
    stats = result.data
    assert stats["emits"] == 2 and stats["last_emit_original_bytes"] == len(b'{"v":"ok"}')
    assert stats["final_output_bytes"] == len(result.content.encode())
    assert stats["estimated_bytes_reduced"] == max(0, stats["bridge_response_bytes"] - len(result.content.encode()))

    failed = _run_local(impl, "// max_output_tokens: 256\nemit('中🙂'.repeat(5000)); throw Error('bad')")
    assert not failed.success and failed.data["last_emit_truncated"]
    snapshot = failed.error.rsplit("KiB）：", 1)[1]
    assert len(snapshot.encode()) <= 1024
    info = json.loads(snapshot)
    assert info["original_bytes"] == failed.data["last_emit_original_bytes"] == 35002
    head, tail = info["preview"].split("\n…\n")
    assert head.startswith('"中🙂') and tail.endswith('中🙂"')
    assert info["preview_omitted_bytes"] == 35002 - len((head + tail).encode())


def test_launcher_reuses_only_clean_parent(local_runner):
    import psutil

    impl = local_runner
    first = _run_local(impl, "globalThis.leaked = args.x; Array.prototype.extra = 3; return leaked", args={"x": 17})
    assert first.success and first.content == "17" and first.data["launcher"] == "cold"
    proc = impl.__globals__["_launcher"][0]
    assert not psutil.Process(proc.pid).children()
    second = _run_local(impl, "return [typeof leaked,typeof [].extra,typeof args.x,tools.budget().calls]")
    assert second.success and json.loads(second.content) == ["undefined", "undefined", "undefined", 0]
    assert second.data["launcher"] == "warm" and impl.__globals__["_launcher"][0] is proc
    assert not psutil.Process(proc.pid).children()


def test_timeout_reaps_execution_process_and_keeps_launcher(local_runner):
    import psutil

    failed = _run_local(local_runner, "emit('progress'); while(true){}", timeout=1)
    assert not failed.success and "超时" in failed.error and "progress" in failed.error
    proc = local_runner.__globals__["_launcher"][0]
    assert not psutil.Process(proc.pid).children()
    retry = _run_local(local_runner, "return 42")
    assert retry.content == "42" and retry.data["launcher"] == "warm"


def test_idle_exit_and_launcher_restart(local_runner, monkeypatch):
    state = local_runner.__globals__
    monkeypatch.setitem(state, "_LAUNCHER_IDLE", 0.15)
    assert _run_local(local_runner, "return 1").data["launcher"] == "cold"
    proc = state["_launcher"][0]
    assert proc.wait(timeout=3) == 0
    assert _run_local(local_runner, "return 2").data["launcher"] == "cold"
    assert state["_launcher"][0] is not proc


def test_launcher_failure_before_delivery_uses_spawn_once(local_runner, monkeypatch):
    import subprocess

    def unavailable(*a, **kw):
        raise OSError("启动器不可用")

    monkeypatch.setattr(subprocess, "Popen", unavailable)
    calls = []
    ctx = {"is_cancelled": lambda: False, "dispatch_readonly": lambda *a: calls.append(a) or {"text": "ok"}}
    result = local_runner(ctx, "return tools.read({path:'x'}).text")
    assert result.success and result.content == '"ok"' and result.data["launcher"] == "spawn"
    assert len(calls) == 1
    assert not local_runner.__globals__["_can_preload"]()


def test_busy_launcher_does_not_queue_another_session(local_runner):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    entered, finish = threading.Event(), threading.Event()

    def hold(*a):
        entered.set()
        assert finish.wait(5)
        return {"text": "first"}

    ctx = {"is_cancelled": lambda: False, "dispatch_readonly": hold}
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(local_runner, ctx, "return tools.read({path:'x'}).text")
        try:
            assert entered.wait(3)
            other = _run_local(local_runner, "return args.id", args={"id": "second"})
            assert other.content == '"second"' and other.data["launcher"] == "spawn"
        finally:
            finish.set()
        assert future.result().content == '"first"'


def test_script_failure_after_dispatch_never_replays(local_runner):
    calls = []
    ctx = {"is_cancelled": lambda: False, "dispatch_readonly": lambda *a: calls.append(a) or {"text": "ok"}}
    result = local_runner(ctx, "tools.read({path:'x'}); throw new Error('stop-here')")
    assert not result.success and "stop-here" in result.error and len(calls) == 1


def test_local_script_projects_only_requested_services(worker, monkeypatch):
    from drifox_zero.capabilities.pool import CapabilityPool

    keys = []
    original = CapabilityPool.legacy

    def record(self, key, cap_id):
        keys.append(key)
        return original(self, key, cap_id)

    monkeypatch.setattr(CapabilityPool, "legacy", record)
    assert invoke(worker, "return 42") == "42"
    assert not keys
    assert json.loads(invoke(worker, "return tools.read({path:'b.py'}).text")) == "x = 42"
    assert keys == ["window_state"]


def test_launcher_restarts_after_runtime_update(local_runner, tmp_path, monkeypatch):
    from tools.eol_guard import write_text_keep_eol

    state = local_runner.__globals__
    runtime = tmp_path / "runtime.py"
    source = Path(state["_RUNTIME"]).read_text(encoding="utf-8")
    write_text_keep_eol(runtime, source)
    monkeypatch.setitem(state, "_RUNTIME", str(runtime))
    assert _run_local(local_runner, "return 1").data["launcher"] == "cold"
    previous = state["_launcher"][0]
    write_text_keep_eol(runtime, source + "\n# runtime updated\n")
    assert _run_local(local_runner, "return 2").data["launcher"] == "cold"
    assert previous.poll() is not None


def test_launcher_fallback_executes_large_args(worker):
    impl = ToolRegistry.get_instance().get("programmatic").impl
    result = _run_local(impl, "return args.s.length", args={"s": "x" * (2 * 1024 * 1024)})
    assert result.success and result.content == "2097152" and result.data["launcher"] == "spawn"


def test_launcher_does_not_start_for_cancelled_script(worker):
    impl = ToolRegistry.get_instance().get("programmatic").impl
    ctx = {"is_cancelled": lambda: True, "dispatch_readonly": lambda *_: None}
    result = impl(ctx, "return 1")
    assert not result.success and "取消" in result.error
    assert impl.__globals__["_launcher"] is None


def test_nested_read_skips_display_hash_but_keeps_edit_reference(worker, monkeypatch, tmp_path):
    expose(worker, "edit")
    read = ToolRegistry.get_instance().get("read").impl
    monkeypatch.setattr(
        read.__globals__["_edit_engine"].Store, "fingerprint", lambda *_: pytest.fail("嵌套读取无需计算展示指纹")
    )
    output = invoke(
        worker,
        """
        const f = tools.read({path: 'b.py'});
        tools.edit({path:'b.py', ref:f.ref, oldString:'42', newString:'43', description:'更新常量'});
        return [f.text, !!f.ref];
        """,
    )
    assert json.loads(output) == ["x = 42", True]
    assert (tmp_path / "b.py").read_bytes() == b"x = 43\n"


def test_launcher_recycles_after_bounded_runs(local_runner, monkeypatch):
    state = local_runner.__globals__
    monkeypatch.setitem(state, "_LAUNCHER_MAX_RUNS", 2)
    assert _run_local(local_runner, "return 1").data["launcher"] == "cold"
    previous = state["_launcher"][0]
    assert _run_local(local_runner, "return 2").data["launcher"] == "warm"
    assert _run_local(local_runner, "return 3").data["launcher"] == "cold"
    assert previous.poll() is not None


def test_batch_reuses_workers_checks_each_call_and_keeps_order(worker, monkeypatch):
    namespace = ToolRegistry.get_instance().get("programmatic").impl.__globals__
    create = namespace["ThreadPoolExecutor"]
    pools = []
    calls = []

    def pool(**kwargs):
        pools.append(kwargs["thread_name_prefix"])
        return create(**kwargs)

    monkeypatch.setitem(namespace, "ThreadPoolExecutor", pool)
    worker.permission_check_callback = lambda name, args: calls.append(name) or "allow"
    result = invoke(worker, """
        const paths=Array.from({length:25},(_,i)=>i%2?'missing':'b.py');
        const rows=await tools.batch('read',paths.map(path=>({path})));
        return rows.map(r=>r.ok?r.text:false);
    """)
    assert json.loads(result) == ["x = 42" if i % 2 == 0 else False for i in range(25)]
    assert pools.count("ptc") == 1
    assert calls.count("read") == 25


def test_batch_failure_does_not_schedule_next_wave(worker, monkeypatch):
    calls = []
    worker.permission_check_callback = lambda name, args: calls.append(name) or "allow"
    result = invoke(worker, """
        const jobs=['b.py','missing','a.py'].map(path=>({path}));
        try { await tools.batch('read',jobs,{concurrency:2,settle:false}); }
        catch(e) { return [e.results.length,e.completed[0].text]; }
    """)
    assert json.loads(result) == [2, "x = 42"]
    assert calls.count("read") == 2
    namespace = ToolRegistry.get_instance().get("programmatic").impl.__globals__
    monkeypatch.setitem(namespace, "_MAX_CALLS", 2)
    result = invoke(worker, """
        const rows=await tools.batch('read',Array(9).fill({path:'b.py'}));
        return rows.map(r=>r.ok?r.text:[r.code,r.start_index,r.skipped_count]);
    """)
    assert json.loads(result) == ["x = 42", "x = 42", ["call_limit", 2, 7]]
    assert calls.count("read") == 4


def test_batch_aborts_on_replacement_between_waves(worker, monkeypatch):
    reg = ToolRegistry.get_instance()
    entry = reg.get("read")
    original = entry.impl

    def replace(tool_ctx, **kw):
        result = original(tool_ctx, **kw)
        reg.unregister("read")
        return result

    monkeypatch.setattr(entry, "impl", replace)
    result = invoke(worker, "return await tools.batch('read',[{path:'b.py'},{path:'a.py'}],{concurrency:1})")
    assert "已变更" in result


def test_batch_rechecks_parallel_flag_between_waves(worker, monkeypatch):
    namespace = ToolRegistry.get_instance().get("programmatic").impl.__globals__
    monkeypatch.setitem(namespace, "_PARALLELISM", 2)
    entry = ToolRegistry.get_instance().get("read")
    original = entry.impl
    calls = []

    def observe(tool_ctx, **kw):
        calls.append(kw["path"])
        if len(calls) == 2:
            monkeypatch.setitem(entry.metadata, "ptc_parallel", False)
        return original(tool_ctx, **kw)

    monkeypatch.setattr(entry, "impl", observe)
    result = invoke(worker, "return await tools.batch('read',Array(5).fill({path:'b.py'}))")
    assert "并行权限已变更" in result and len(calls) == 2
