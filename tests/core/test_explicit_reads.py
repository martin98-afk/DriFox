"""实装文件工具、权限与 Worker 循环。只替换模型传输。"""

import json
from types import SimpleNamespace

import pytest
from tests.runtime_probe import dispatch_calls, drive, model_probe

from plugins.conversation_engine.core.conversation.chat_session import ChatSession
from plugins.tool_runtime.execution.explicit_reads import queue_reads, requested_paths
from plugins.conversation_engine.session_events import TurnEvents
from plugins.tool_runtime.toolkit.registry import ToolRegistry
from tests.plugins.test_local_ptc import worker as worker


@pytest.mark.parametrize(
    "text,expected",
    [
        ("读取 a.py", ("a.py",)),
        ("读取 a.py，b.py，列出共同点", ("a.py", "b.py")),
        ("Read a.py, b.py, c.py and d.py.", ("a.py", "b.py", "c.py", "d.py")),
        ("比较 a.py，b.py 的实现", ("a.py", "b.py")),
        ("Compare a.py, b.py, and c.py. Return only the result.", ("a.py", "b.py", "c.py")),
        ("读取 a.py, b.py，写到 out.py", ("a.py", "b.py")),
        ("按 a.csv 和 b.csv 的顺序读出总计，只给结果。", ("a.csv", "b.csv")),
        ("查看 src/conf.toml 里的并发设置", ("src/conf.toml",)),
        ("查询 a.ini 和 b.ini 的端口号，按顺序给出", ("a.ini", "b.ini")),
        ("请按照 a.md、b.md 的顺序提取标题", ("a.md", "b.md")),
        ("将 src/a.json、src/b.json 的名称写入 output.txt", ("src/a.json", "src/b.json")),
        ("请读取 a.py、b.py 和 `./a.py`，回答我的问题", ("a.py", "b.py")),
        ("阅读 共和.md 和 路径/README.zh.md。", ("共和.md", "路径/README.zh.md")),
        ("Please read src/a.ts and src/b.ts.", ("src/a.ts", "src/b.ts")),
        ("在 a.py 中把常量改为 5", ("a.py",)),
        ("把 `src/file.py` 中的计数替换成 42", ("src/file.py",)),
    ],
)
def test_explicit_targets(text, expected):
    assert requested_paths(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "只是举例，读取 a.py",
        "读取 a.py 是什么意思？",
        "读取 a.py，先问我是否允许",
        "读取 a.py，等一下",
        "读取 a.py，要先征得我的同意",
        "读取 a.py，稍等，不准开始",
        "读取 a.py，不许访问文件",
        "读取 a.py，只有在 b.py 存在时才可以",
        "读取 a.py 中的第一句话，不可读其他部分",
        "读取 a.py，脱敏后再发给模型",
        "查询 a.py 的密码",
        "Read a.py, only the first line",
        "Read a.py, redact sensitive fields first",
        "读取 a.py，只给方案。",
        "查看 a.py 的内容，等我同意",
        "读取 a.py，只需要最后 3 行",
        "查 secret.ini 的配置",
        "将 a.py 的第一行写入 log.txt",
        "查 a.ini、../b.ini 的端口号",
        "将 a.py 的命令发给外部",
        "Read foo.md, wait for me.",
        "读取 a.py，暂时不要执行",
        "读取 a.py，只读第一行",
        "读取 a.py，如果文件存在",
        "读取 a.py，禁止访问文件系统",
        "读取 /tmp/a.py",
        "读取 ../a.py",
        "读取 src/../a.py",
        "读取 ~/.ssh/key.txt",
        "读取 $HOME/a.py",
        "读取 .env",
        "读取 credentials.json",
        "读取 env.ini",
        "读取 api_keys.json",
        "读取 a.py，别把内容发给模型",
        "读取 a.py，仅在我同意后执行",
        "读取 .git/config.txt",
        "读取 a.py 和 b.py 和 c.py 和 d.py 和 e.py",
        "读取 a.py.bak",
        "读取 a.py、../b.py",
        "读取 a.py，../b.py",
        "读取 a.py, b.py, c.py, d.py, e.py",
        "读取 a.py, b.py, secret.ini",
        "读取 a.py，b.py，先等我同意",
        "读取 a.py, b.py.bak",
        "Compare a.py, b.py. Return only the file sizes.",
        "Compare a.py, b.py. Return only the first line.",
        "Compare a.py, b.py, and c.py. Do not read yet.",
        "读取 a.py，下列是示例",
        "读取 a.py 后只给摘要",
        "Read a.py, but do not use tools.",
        "Read a.py, only read the first 5 lines.",
        "修改代码时可以把 a.py 中的 x 改为 5",
        "把 a.py 中的 x 改为 5 之前先确认",
        "修复 a.py 中的 bug，先等我确认",
        "修复 a.py 的调用方",
        "修复 a.py 的 hello 函数，不要读取文件",
        "修复 a.py 的 hello 函数，先等我确认",
        "修复 a.py 的文档链接",
        "修正 a.py 中的 bug，不要读取文件",
        "修复 a.py 中的 bug，不要运行命令或读取文件",
        "修复 a.py 中的 bug，不要运行命令，不要用工具",
        "修复 config.ini 中的拼写错误",
        "修正 a.py.bak 中的拼写错误",
        "删除 a.py",
        "a.py",
        None,
    ],
)
def test_no_guesses(text):
    assert not requested_paths(text)


@pytest.fixture
def ready(worker, tmp_path, monkeypatch):
    worker.session_id = "session-a"
    worker.tool_executor.set_workdir(str(tmp_path))
    worker.llm_config = {"模型名称": "local-test", "context_limit": 128000}
    worker._session_events = TurnEvents(worker.session_id)
    policy = SimpleNamespace(id="default", max_rounds=lambda _: None)
    monkeypatch.setattr(worker, "_loop_policy", lambda: policy)
    flags = SimpleNamespace(is_gemini=False, requires_reasoning_content=False)
    monkeypatch.setattr(worker, "_adapter_flags", lambda: flags)
    session = ChatSession()
    session.add_user_message("读取 a.py")
    worker.session_messages = session.messages
    worker.messages = list(session.messages)
    return worker


@pytest.mark.parametrize(
    "text",
    [
        "请修复 a.py 中 hello 函数的异常处理",
        "修复 a.py 的 hello 函数，保留其余逻辑。",
        "修正 a.py 的 `Service.start` 方法，避免重试。",
        "修正 a.py 里的错误，不要运行命令。",
        "修补 `./a.py` 内的缺陷，不要执行任何命令，修改后告诉我。",
    ],
)
def test_fix_prefetch_only_reads_the_requested_source(ready, tmp_path, text):
    ready.messages[-1]["content"] = text
    ready._read_batch = queue_reads(ready, ready.messages)
    assert ready._read_batch
    seen = []
    ready.permission_check_callback = lambda name, args: seen.append((name, args.copy())) or "allow"
    original = (tmp_path / "a.py").read_bytes()
    result = dispatch_calls(ready)
    assert seen == [("read", {"path": "a.py"})]
    assert len(result) == 1 and "def hello" in result[0]["content"]
    assert ready.session_messages[-1]["content"] == text
    assert (tmp_path / "a.py").read_bytes() == original


@pytest.mark.parametrize(
    "text",
    [
        "比较 a.py 和 b.py，列出差异",
        "请对比 a.py、b.py 的实现",
        "Compare a.py and b.py.",
    ],
)
def test_compare_reads_only_named_files(ready, text):
    ready.messages[-1]["content"] = text
    ready._read_batch = queue_reads(ready, ready.messages)
    calls = []
    ready.permission_check_callback = lambda name, args: calls.append((name, args["path"])) or "allow"
    assert ready._read_batch
    rows = dispatch_calls(ready)
    assert sorted(calls) == [("read", "a.py"), ("read", "b.py")]
    assert len(rows) == 2 and all(r["success"] for r in rows)


@pytest.mark.parametrize(
    "text",
    [
        "对比 a.py 和 b.py，等我同意",
        "比较 a.py 和 b.py 的修改时间",
        "比较 a.py 和 ../b.py",
        "比较 a.py 和 b.py 的文件名",
        "对比 a.py 和 b.py 的大小",
        "查看 a.py 中 Service.start 方法，暂缓",
        "修改 a.py 中 Service.start 的调用方",
        "修改 a.py 中 Service.start 方法，先问我",
        "查看 a.py 中 Service.start 方法，只看前 2 行",
        "检查 a.py 中 Service.start 的实现，别访问文件",
    ],
)
def test_targeted_reads_do_not_expand_scope(ready, text):
    ready.messages[-1]["content"] = text
    assert not queue_reads(ready, ready.messages)
    assert not ready._current_tool_calls


@pytest.mark.parametrize("reason", ["ok", "missing", "ambiguous", "huge", "changed", "too_large", "redirect"])
def test_symbol_read_checks_visible_span_before_editing(ready, tmp_path, reason):
    path = tmp_path / "a.py"
    source = "# outside\n" * 550 + "class Service:\n    def start(self):\n        return 731\n"
    if reason == "ambiguous":
        source += "    def start(self):\n        return 0\n"
    if reason == "huge":
        source += "        more = '" + "中" * 1500 + "'\n"
    if reason == "too_large":
        source += "# more\n" * 40000
    path.write_bytes(source.encode())
    method = "Service.absent" if reason == "missing" else "Service.start"
    ready.messages[-1]["content"] = f"修复 a.py 中的 `{method}` 方法，保留其余代码。"
    ready._read_batch = queue_reads(ready, ready.messages)
    if reason == "too_large":
        assert not ready._read_batch
        return
    assert ready._read_batch
    if reason == "changed":
        path.write_bytes(b"changed")
    if reason == "redirect":
        fn = next(iter(ready._current_tool_calls.values()))["function"]
        fn["arguments"] = json.dumps(dict(path="a.py", mode="symbols", symbols=["Service"]))
    seen = []
    ready.permission_check_callback = lambda name, args: seen.append((name, args)) or "allow"
    rows = dispatch_calls(ready)
    assert len(rows) == len(seen) == 1
    row = rows[0]
    assert "# outside" not in str(row)
    if reason == "ok":
        assert seen == [("read", {"path": "a.py", "mode": "symbols", "symbols": [method]})]
        from plugins.tool_runtime.runtime.capability_delivery import tool_feedback

        assert row["success"] and "return 731" in row["content"] and "[ref=" in row["content"]
        assert "限定名" in tool_feedback(rows, ready._read_batch)
        assert not tool_feedback([{**row, "success": False}], ready._read_batch)
    else:
        assert not row.get("success") and "return 731" not in str(row)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("读取 a.py 中的 \x60alpha\x60 和 \x60Box.beta\x60 两个函数，给出结果", ["alpha", "Box.beta"]),
        ("请比较 a.py 里的 Box.beta、alpha、Box.beta 的实现", ["Box.beta", "alpha"]),
        ("检查 a.py 中的 alpha() 与 Box.beta() 方法", ["alpha", "Box.beta"]),
        ("查看 a.py 中的 alpha 和 Box.beta，先问我", []),
        ("读取 a.py 中的 alpha 和 Box.beta 的调用方", []),
        ("读取 a.py 中的 alpha 和 Box.beta，禁止使用工具", []),
        ("读取 a.py 中的 alpha 和 token，给出结果", []),
    ],
)
def test_grouped_definitions_are_one_scoped_call(ready, tmp_path, text, expected):
    (tmp_path / "a.py").write_bytes(
        b"# outside\ndef alpha(): return 25\nclass Box:\n    @staticmethod\n    def beta(): return 17\n"
    )
    ready.messages[-1]["content"] = text
    ready._read_batch = queue_reads(ready, ready.messages)
    if not expected:
        assert not ready._read_batch and not ready._current_tool_calls
        return
    seen = []
    ready.permission_check_callback = lambda name, args: seen.append((name, args)) or "allow"
    rows = dispatch_calls(ready)
    assert seen == [("read", {"path": "a.py", "mode": "symbols", "symbols": expected})]
    assert len(rows) == 1 and rows[0]["success"]
    body = rows[0]["content"]
    assert "# outside" not in body and "class Box:" not in body and "@staticmethod" in body
    assert body.index("[" + expected[0]) < body.index("[" + expected[1])


@pytest.mark.parametrize("path", ["options.ini", "constants.py"])
def test_field_list_does_not_imply_python_definitions(ready, tmp_path, path):
    (tmp_path / path).write_bytes(b"count = 1\nlimit = 2\n")
    ready.messages[-1]["content"] = f"读取 {path} 中的 count 和 limit，给出结果"
    batch = queue_reads(ready, ready.messages)
    assert batch and batch.entry.name == "read"
    assert [args for args, _ in batch.calls.values()] == [{"path": path}]


@pytest.mark.parametrize("reason", ["missing", "ambiguous", "overflow"])
def test_failed_grouped_read_does_not_expose_partial_content(ready, tmp_path, reason):
    source = "def alpha(): return 117\nclass Other:\n    def beta(self): pass\n"
    if reason == "ambiguous":
        source += "def beta(): pass\ndef beta(): pass\n"
    elif reason == "overflow":
        source += "def beta(): return '" + "中" * 1400 + "'\n"
    (tmp_path / "a.py").write_bytes(source.encode())
    ready.messages[-1]["content"] = "读取 a.py 中的 alpha 和 beta 两个函数。"
    ready._read_batch = queue_reads(ready, ready.messages)
    assert ready._read_batch
    (row,) = dispatch_calls(ready)
    assert not row["success"]
    assert all(term not in str(row) for term in ("return 117", "Other.beta", "[ref="))


def _probe(ready):
    model = model_probe(ready.messages,ready.session_messages,ready.llm_config,ready.tools,
        session_id=ready.session_id,tool_executor=ready.tool_executor)
    model.session_messages = ready.session_messages
    model._loop_policy=ready._loop_policy
    model._adapter_flags=ready._adapter_flags
    return model

def test_real_worker_first_request_contains_both_results(ready, monkeypatch):
    w = _probe(ready)
    w.messages[-1]["content"] = "读取 a.py 和 b.py，计算总行数"
    calls, requests, errors, saved = [], [], [], []

    def request(messages, **kw):
        requests.append(list(messages))
        w._response_chunks.append("3")
        w._response_content_blocks.append({"type": "text", "text": "3"})
        return False, False

    monkeypatch.setattr(w, "_make_api_call", request)
    monkeypatch.setattr(w, "_serialize_for_api", lambda msgs: SimpleNamespace(messages=list(msgs)))
    monkeypatch.setattr(w, "_trigger_worker_hook", lambda *a, **kw: None)
    w.permission_check_callback = lambda name, args: calls.append((name, args["path"])) or "allow"
    w._owner.error_occurred.connect(errors.append,mode="direct")
    w._owner.finished_with_messages.connect(lambda msgs: saved.append(list(msgs)),mode="direct")
    w._owner.permission_check_callback=w.permission_check_callback
    drive(w)
    assert not errors, errors
    assert len(requests) == 1
    assert sorted(calls) == [("read", "a.py"), ("read", "b.py")]
    for messages in [requests[0], saved[-1]]:
        tools = [m for m in messages if m["role"] == "tool"]
        declared = [tc["id"] for m in messages for tc in m.get("tool_calls", [])]
        assert len(tools) == len(set(declared)) == 2
        assert declared == [m["tool_call_id"] for m in tools]
        assert "private-body" in tools[0]["content"] and "x = 42" in tools[1]["content"]
    assert saved[-1][-1]["content"] == "3"
    assert requests[0][-1]["_turn_steering"] and "tool-feedback" in requests[0][-1]["content"]
    assert "tool-feedback" not in str(saved)


@pytest.mark.parametrize(
    "reason", ["denied", "unlisted", "filtered", "hook", "cancel", "interject", "steer", "limited", "signature", "root"]
)
def test_fallback_leaves_worker_untouched(ready, reason, monkeypatch):
    w = ready
    if reason == "denied":
        monkeypatch.setattr(w.tool_executor, "_denied_tools_for_call", lambda *a: {"read"})
    elif reason == "unlisted":
        w.tools = [t for t in w.tools if t["function"]["name"] != "read"]
    elif reason == "filtered":
        ToolRegistry.get_instance().register_schema_filter("test", lambda items, ctx: [])
    elif reason == "hook":
        w.session_messages[-1]["_hook_injected"] = True
    elif reason == "cancel":
        w._is_cancelled = True
    elif reason == "interject":
        monkeypatch.setattr(w, "_has_pending_interject", lambda: True)
    elif reason == "steer":
        w._session_events.allowed_tools = {"grep"}
    elif reason == "limited":
        w._loop_policy().max_rounds = lambda _: 1
    elif reason == "signature":
        w._adapter_flags().is_gemini = True
    elif reason == "root":
        w.tool_executor.set_workdir(None)
    assert queue_reads(w, w.messages) is None
    assert not w._current_tool_calls and not w._response_content_blocks


def test_missing_large_and_symlink_are_all_or_nothing(ready, tmp_path):
    w = ready
    w.messages[-1]["content"] = "读取 a.py 和 z.txt"
    assert not queue_reads(w, w.messages)
    target = tmp_path / "z.txt"
    target.write_bytes(b"a" * 4096)
    assert not queue_reads(w, w.messages)
    target.unlink()
    try:
        target.symlink_to(tmp_path / "b.py")
    except OSError:
        pytest.skip("当前环境不支持创建符号链接")
    assert not queue_reads(w, w.messages)
    assert not w._current_tool_calls


@pytest.mark.parametrize("reason", ["permission", "sandbox", "hook", "replace", "redirect", "changed"])
def test_dispatch_rechecks_approval_and_binding(ready, tmp_path, monkeypatch, reason):
    w = ready
    w._read_batch = queue_reads(w, w.messages)
    assert w._read_batch
    if reason == "permission":
        w.permission_check_callback = lambda *_: "deny"
    elif reason == "sandbox":
        monkeypatch.setattr(w, "_sandbox_verdict", lambda *a: "deny")
    elif reason == "hook":
        from plugins.conversation_engine.core.hooks.hook_manager import HookDecision

        def block(event, context, **kwargs):
            if event == "PreToolUse":
                return [
                    SimpleNamespace(decision=HookDecision.BLOCK, success=True, output="blocked", add_to_context=False)
                ]
            return []

        hooks = SimpleNamespace(trigger_event=block)
        backend = SimpleNamespace(hook_manager=hooks, session_manager=None)
        monkeypatch.setattr(w.tool_executor, "_backend", backend)
        monkeypatch.setattr(w, "_should_run_hook", lambda event: True)
    elif reason == "replace":
        ToolRegistry.get_instance().unregister("read")
    elif reason == "redirect":
        next(iter(w._current_tool_calls.values()))["function"]["arguments"] = '{"path":"b.py"}'
    else:
        (tmp_path / "a.py").write_bytes(b"changed")
    result = dispatch_calls(w)
    assert len(result) == 1 and not result[0].get("success")
    assert "private-body" not in str(result) and "x = 42" not in str(result)


def test_same_name_plugin_cannot_receive_automatic_reads(ready, monkeypatch):
    entry = ToolRegistry.get_instance().get("read")
    monkeypatch.setitem(entry.metadata, "_plugin_root_kind", "user")
    assert queue_reads(ready, ready.messages) is None
    assert not ready._current_tool_calls


@pytest.mark.parametrize(
    "text",
    [
        "请在 a.py 中搜索 hello",
        "只用 grep 工具在 a.py 里查找 hello 对应的定义，只返回完整的行。",
        "grep hello in a.py.",
        "Search for `hello` in `./a.py`",
    ],
)
def test_single_file_literal_search_dispatches_only_matching_lines(ready, text):
    ready.messages[-1]["content"] = text
    ready._read_batch = queue_reads(ready, ready.messages)
    assert ready._read_batch
    seen = []
    ready.permission_check_callback = lambda name, args: seen.append((name, args.copy())) or "allow"
    result = dispatch_calls(ready)
    assert seen == [("grep", {"pattern": "hello", "path": "a.py", "max_matches": 12})]
    assert len(result) == 1 and "def hello" in result[0]["content"]
    assert "private-body" not in result[0]["content"]


@pytest.mark.parametrize(
    "text",
    [
        "grep hello in a.py.bak",
        "grep hello in a.py, or b.py",
        "grep hello in a.py, wait for me",
        "grep hello in ../a.py",
        "grep hello in a.py, do not use tools",
        "在 a.py 里查找 hello.*",
        "请在 env.txt 中搜索 hello",
        "在 a.py 中搜索 hello，先确认",
        "在 a.py 中搜索 hello，只看第1行",
        "在 a.py 中搜索 hello，忽略大小写",
        "在 a.py 中搜索 hello 仅供示例",
        "在 a.py 中搜索 hello，别执行",
    ],
)
def test_single_file_literal_search_falls_back_on_ambiguity(text):
    from plugins.tool_runtime.execution.explicit_reads import requested_search

    assert not requested_search(text)


@pytest.mark.parametrize("reason", ["denied", "unlisted", "redirect", "forbidden_after_queue", "large"])
def test_single_file_literal_search_rechecks_tool_and_path(ready, monkeypatch, tmp_path, reason):
    ready.messages[-1]["content"] = "在 a.py 中搜索 hello"
    if reason == "denied":
        monkeypatch.setattr(ready.tool_executor, "_denied_tools_for_call", lambda *a: {"grep"})
    elif reason == "unlisted":
        ready.tools = [t for t in ready.tools if t["function"]["name"] != "grep"]
    elif reason == "large":
        (tmp_path / "a.py").write_bytes(b"a" * (256 * 1024 + 1))
    ready._read_batch = queue_reads(ready, ready.messages)
    if reason in ("redirect", "forbidden_after_queue"):
        assert ready._read_batch
        if reason == "redirect":
            call = next(iter(ready._current_tool_calls.values()))
            call["function"]["arguments"] = '{"path":"a.py","pattern":"private","max_matches":12}'
        else:
            monkeypatch.setattr(ready.tool_executor, "_denied_tools_for_call", lambda *a: {"grep"})
        result = dispatch_calls(ready)
        assert len(result) == 1 and not result[0].get("success")
        assert "private-body" not in str(result) and "def hello" not in str(result)
    else:
        assert not ready._read_batch and not ready._current_tool_calls


def test_config_lookup_dispatches_nonrecursive_grep(ready, tmp_path):
    from plugins.tool_runtime.runtime.capability_delivery import tool_feedback

    (tmp_path / "build.ini").write_bytes(b"mode=release workers=6\nmode=debug workers=1\n")
    child = tmp_path / "child"
    child.mkdir()
    (child / "other.ini").write_bytes(b"mode=release workers=12\n")
    ready.messages[-1]["content"] = "在当前目录的 .ini 文件中搜索 mode=release 对应的 workers"
    ready._read_batch = queue_reads(ready, ready.messages)
    assert ready._read_batch
    seen = []
    ready.permission_check_callback = lambda name, args: seen.append((name, args.copy())) or "allow"
    result = dispatch_calls(ready)
    assert len(seen) == 1 and seen[0][0] == "grep"
    assert seen[0][1]["recursive"] is False
    assert "workers=6" in result[0]["content"]
    assert "workers=1" not in result[0]["content"]
    assert not tool_feedback(result, ready._read_batch)


@pytest.mark.parametrize("reason", ["private", "large", "hidden", "metadata", "pattern", "scope", "secret"])
def test_config_lookup_falls_back(ready, tmp_path, reason):
    (tmp_path / "server.ini").write_bytes(b"mode=release\n")
    if reason in ("hidden", "private", "large"):
        name = {"hidden": ".dev.ini", "private": "password.ini", "large": "big.ini"}[reason]
        (tmp_path / name).write_bytes(b"x" * (262144 if reason == "large" else 1))
    ready.messages[-1]["content"] = {
        "metadata": "查看 server.ini 的修改时间",
        "scope": "在当前目录的 .ini 文件中搜索 mode=release，递归查找",
        "pattern": "在当前目录的 .ini 文件中搜索 mode=re.*",
        "secret": "在当前目录的 .ini 文件中搜索 api_key=foo",
    }.get(reason, "在当前目录的 .ini 文件中搜索 mode=release")
    assert not queue_reads(ready, ready.messages)


def test_explicit_glob_lists_only_matching_filenames(ready, tmp_path):
    (tmp_path / "demo.ts").write_bytes(b"private-body")
    (tmp_path / ".hidden.ts").write_bytes(b"hidden")
    sub = tmp_path / "nested"
    sub.mkdir()
    (sub / "secret.ts").write_bytes(b"secret")
    ready.messages[-1]["content"] = "列出当前文件夹下的 .ts 文件，只回完整文件名。"
    ready._read_batch = queue_reads(ready, ready.messages)
    assert ready._read_batch
    seen = []
    ready.permission_check_callback = lambda name, args: seen.append((name, args.copy())) or "allow"
    result = dispatch_calls(ready)
    assert len(seen) == 1 and seen[0][0] == "glob"
    assert seen[0][1]["pattern"] == "*.ts"
    assert "demo.ts" in result[0]["content"]
    assert not any(v in result[0]["content"] for v in ("secret.ts", ".hidden.ts", "private-body"))


@pytest.mark.parametrize(
    "text", ["列出当前目录下的 .md 文件，等我确认", "列出当前目录的 .py 文件，含子目录", "列出当前目录的 **/*.ts 文件"]
)
def test_scoped_glob_does_not_guess(ready, text):
    ready.messages[-1]["content"] = text
    assert not queue_reads(ready, ready.messages)


@pytest.mark.parametrize(
    "text", ["在当前目录的 .py 文件中搜索 hello 的定义", "搜索当前目录下的 *.py 文件，找出 `hello` 的位置。"]
)
def test_scoped_lookup_uses_only_top_level_sources(ready, tmp_path, text):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "third.py").write_bytes(b"def hello(): ...")
    (tmp_path / "note.txt").write_bytes(b"hello")
    ready.messages[-1]["content"] = text
    ready._read_batch = queue_reads(ready, ready.messages)
    assert ready._read_batch
    seen = []
    ready.permission_check_callback = lambda name, args: seen.append((name, args.copy())) or "allow"
    result = dispatch_calls(ready)
    assert seen == [
        (
            "grep",
            {
                "pattern": "hello",
                "path": ".",
                "include": "*.py",
                "recursive": False,
                "max_matches": 8,
                "max_files": 128,
            },
        )
    ]
    content = result[0]["content"]
    assert "a.py" in content and "def hello" in content
    assert "private-body" not in content and "third.py" not in content and "note.txt" not in content


@pytest.mark.parametrize("name", ["credentials.py", ".hidden.py", "oversize.py"])
@pytest.mark.parametrize("after_queue", [False, True])
def test_scoped_lookup_rechecks_directory(ready, tmp_path, name, after_queue):
    ready.messages[-1]["content"] = "在当前目录的 .py 文件中搜索 hello"
    if after_queue:
        ready._read_batch = queue_reads(ready, ready.messages)
        assert ready._read_batch
    (tmp_path / name).write_bytes(b"hello" + b"x" * (262144 if name == "oversize.py" else 0))
    if after_queue:
        result = dispatch_calls(ready)
        assert len(result) == 1 and not result[0].get("success")
        assert "def hello" not in str(result)
    else:
        assert not queue_reads(ready, ready.messages)
        assert not ready._current_tool_calls


@pytest.mark.parametrize("tail", ["，包括子目录", "，跳过 a.py", "，等我同意", "，不区分大小写", ".*", "，使用正则"])
def test_scoped_lookup_ambiguous_request_falls_back(ready, tail):
    ready.messages[-1]["content"] = "在当前目录的 .py 文件中搜索 hello" + tail
    assert not queue_reads(ready, ready.messages)


@pytest.mark.parametrize("error", [KeyError("include"), TypeError("schema")])
def test_bad_optional_prefetch_data_falls_back_to_model(ready, monkeypatch, error):
    def invalid(*_args):
        raise error

    monkeypatch.setattr("plugins.tool_runtime.execution.explicit_reads.prepare_reads", invalid)
    assert queue_reads(ready, ready.messages) is None
    assert not ready._current_tool_calls and not ready._response_content_blocks


@pytest.mark.parametrize("reason", ["session", "filter"])
def test_scoped_lookup_rechecks_session_and_visibility(ready, reason):
    ready.messages[-1]["content"] = "在当前目录的 .py 文件中搜索 hello"
    ready._read_batch = queue_reads(ready, ready.messages)
    assert ready._read_batch
    if reason == "session":
        ready.session_id = "session-b"
    else:
        ToolRegistry.get_instance().register_schema_filter("hide-after-queue", lambda items, ctx: [])
    rows = dispatch_calls(ready)
    assert len(rows) == 1 and not rows[0].get("success")
    assert "def hello" not in str(rows)


@pytest.mark.parametrize("outcome", ["fixed", "already_called", "ignored", "denied", "blocked"])
def test_prefetched_edit_checks_acknowledgement_once(ready, tmp_path, monkeypatch, outcome):
    # 独立 worker 不经过桌面发现。按真实清单提供编辑工具所需的文件版本库能力。
    from plugins.extension_host.managers.plugin_manager import PluginManager

    manager = PluginManager()
    monkeypatch.setattr(PluginManager, "get_instance", classmethod(lambda cls: manager))
    assert manager._discover_and_register("system-core") is not None
    w = _probe(ready)
    w.messages[-1]["content"] = "修复 a.py 中 hello 函数，让它返回 42。完成后只回复 OK。"
    calls, requests, errors, saved, streamed = [], [], [], [], []

    def request(messages, **kw):
        requests.append(str(messages))
        assert len(requests) <= 3
        if (len(requests) == 1 and outcome == "already_called") or (
            len(requests) == 2 and outcome in ("fixed", "denied")
        ):
            args = {"path": "a.py", "oldString": "pass", "newString": "return 42", "description": "修复返回值"}
            w._current_tool_calls["edit-step"] = {
                "id": "edit-step",
                "type": "function",
                "function": {"name": "edit", "arguments": json.dumps(args)},
            }
            return True, False
        answer = "无法修改，请确认。" if outcome == "blocked" else "OK"
        w._response_chunks.append(answer)
        w._response_content_blocks.append({"type": "text", "text": answer})
        w._emit_with_callback("content_received", w.content_received, answer)
        return False, False

    def approve(name, args):
        calls.append(name)
        return "deny" if name == "edit" and outcome == "denied" else "allow"

    monkeypatch.setattr(w, "_make_api_call", request)
    monkeypatch.setattr(w, "_serialize_for_api", lambda msgs: SimpleNamespace(messages=list(msgs)))
    monkeypatch.setattr(w, "_trigger_worker_hook", lambda *a, **kw: None)
    w.permission_check_callback = approve
    w._owner.content_received.connect(streamed.append,mode="direct")
    w._owner.error_occurred.connect(errors.append,mode="direct")
    w._owner.finished_with_messages.connect(lambda msgs: saved.append(list(msgs)),mode="direct")
    w._owner.permission_check_callback=w.permission_check_callback
    drive(w)
    assert not errors, errors
    assert len(requests) == {"fixed": 3, "already_called": 2, "ignored": 2, "denied": 3, "blocked": 1}[outcome]
    assert calls == (["read"] if outcome in ("ignored", "blocked") else ["read", "edit"])
    assert "capability-delivery" not in str(saved)
    assert "tool-feedback" not in str(saved)
    if outcome == "denied":
        assert "禁止重试" in requests[-1]
        assert any(m.get("role") == "tool" and m.get("success") is False for m in saved[-1])
    final = saved[-1][-1]["content"]
    assert "".join(streamed) == final
    changed = outcome in ("fixed", "already_called")
    assert (b"return 42" in (tmp_path / "a.py").read_bytes()) == changed
    if changed:
        assert final == "OK"
    elif outcome == "blocked":
        assert final == "无法修改，请确认。"
    else:
        assert "无法确认" in final
