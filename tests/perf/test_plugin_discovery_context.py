"""真实插件、压缩检查点和跨轮任务。仅使用临时项目与内存待办。"""

import json
import os
import secrets
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import pytest

from drifox_coding import files as native_files
from plugins.session_backend.core.conversation.chat_session import ChatSession
from plugins.session_backend.core.engines.ui.engine import UIEngine
from plugins.foundation.infra.token_estimator import count_messages_tokens, count_tools_tokens
from plugins.model_backend.inference.model_exchange import ModelExchange
from plugins.tool_backend.loaders.plugin_tool_loader import _PluginRegistryProxy, load_plugin_tools
from plugins.model_backend.registries.model_adapter_registry import ModelAdapterRegistry
from plugins.model_backend.registries.serializer_registry import SerializerRegistry
from plugins.model_backend.registries.stream_sink_registry import StreamSinkRegistry
from plugins.model_backend.registries.transport_registry import TransportRegistry
from plugins.tool_backend.toolkit import compact_tool_schemas
from plugins.foundation.utils.config import Settings
from tests.core.tool_discovery_fixtures import lab as lab
from tests.core.test_codex_context import settings as context_settings  # noqa: F401
from tests.runtime_probe import drive, model_probe
from tools.eol_guard import write_text_keep_eol as write

pytestmark = pytest.mark.perf
_FILES = {"scan_repo", "list", "read", "glob", "grep"}
_ALLOWED = _FILES | {"todowrite", "todoread", "tool_search", "tool_execute"}


@pytest.fixture
def project(lab, context_settings, tmp_path, monkeypatch, qapp):  # noqa: F811
    root = tmp_path / "project"
    root.mkdir()
    lab.ex._workdir = lab.ex._builtin_tools.workdir = str(root)
    cfg = Settings.get_instance()
    for key, value in dict(tool_loading="auto", pinned_tools=[], mcp_enabled=False).items():
        setattr(cfg, key, SimpleNamespace(value=value))
    proxy = _PluginRegistryProxy(lab.reg, "system-core")
    files = import_module("plugins.system-core.tools.file_tools")
    files.register(proxy)
    import_module("plugins.system-core.tools.task_tools").register(proxy)
    for name in set(lab.reg.names()) - _ALLOWED:
        lab.reg.unregister(name)
    assert set(lab.reg.names()) == _ALLOWED
    original = files._resolve

    def resolve(workdir, path):
        target = original(workdir, path).resolve()
        if not target.is_relative_to(root.resolve()):
            raise PermissionError("测试工具只能访问临时样本目录")
        return target

    # 桌面插件与 Fox 原生文件工具使用独立的模块实例，两边都限制在样本目录。
    monkeypatch.setattr(files, "_resolve", resolve)
    monkeypatch.setattr(native_files, "_resolve", resolve)
    for cls, module, capability in [
        (TransportRegistry, "system-transports.transports.anthropic_messages", "model.transport.register"),
        (SerializerRegistry, "system-serializers.serializers.openai", "model.serializer.register"),
        (StreamSinkRegistry, "system-stream-sinks.stream_sinks.openai_chat", "model.stream.register"),
        (ModelAdapterRegistry, "system-model-adapters.model_adapters.openai_family", "model.adapter.register"),
    ]:
        instance = cls()
        import_module("plugins." + module).register({capability: instance.register})
        monkeypatch.setattr(cls, "get_instance", staticmethod(lambda reg=instance: reg))
    engine = UIEngine.__new__(UIEngine)
    engine._current_agent = "build"
    engine._tool_resources = None
    engine._aggregate_tools = lambda session_id: (lab.reg.schemas(), {})
    session = ChatSession()
    lab.ex.set_session_context(session.session_id)
    context_settings.update(
        codex_user_tokens=180,
        codex_recent_tokens=180,
        codex_summary_tokens=1600,
        codex_auto_compact_limit=55,
        codex_summary_parts=2,
    )
    return SimpleNamespace(root=root, engine=engine, session=session, lab=lab, settings=context_settings)


def _system_catalog(project, monkeypatch):
    # 加载仓库现有的系统工具。仅提供元数据作为候选，实际执行始终限定在临时数据集。
    lab = project.lab
    from drifox_zero import sdk

    monkeypatch.setattr(sdk, "get_local_skills", lambda *a, **kw: [])
    resolve = lab.reg.get("read").impl.__globals__["_resolve"]
    loaded = load_plugin_tools(lab.reg, [Path(__file__).resolve().parents[2] / "plugins"])
    assert "system-core" in loaded and "assistant_hub" in loaded
    for name in _FILES:
        entry = lab.reg.get(name)
        assert entry.source == "plugin:system-core"
        monkeypatch.setitem(entry.impl.__globals__, "_resolve", resolve)
    lab.denied.update({"mcp", "mcp_manage", "subagent", "skill", *lab.reg.team_only_tools()})
    schemas = compact_tool_schemas([s for s in lab.reg.schemas() if s["function"]["name"] not in lab.denied])
    project.engine._aggregate_tools = lambda session_id: (schemas, {})
    return len(schemas)


def _dataset(project):
    root = project.root
    choices = ["Q" + secrets.token_hex(3) for _ in range(3)]
    folder = "ship_" + secrets.token_hex(3)
    (root / folder).mkdir()
    (root / "records").mkdir()
    (root / "proof").mkdir()
    write(
        root / folder / "index.txt",
        "本期批次目录为 records/。核对对应线路编号的 route 字段，凭文件内指定路径回读凭证。\n",
    )
    receipts = []
    for route in choices:
        receipt = secrets.token_hex(6)
        receipts.append(receipt)
        target = "proof/" + secrets.token_hex(4) + ".txt"
        write(root / target, "receipt=" + receipt + "\n")
        route_file = "records/" + secrets.token_hex(4) + ".route"
        write(root / route_file, "route=" + route + "\nsource=" + target + "\n")
        if route == choices[1]:
            project.proof = target
            project.record = route_file
            project.index = folder + "/index.txt"
    project.route = choices[1]
    return choices, receipts, folder


def _pad(session, start, count):
    for i in range(start, start + count):
        session.add_user_message(f"只归档第 {i} 期历史周报。")
        session.add_assistant_message((f"历史统计 {i}，系统日志已核对。没有待执行事项。" * 5) + "归档结束。")


def _scenario(project, goal=False):
    session = project.session
    choices, receipts, folder = _dataset(project)
    session.add_user_message(f"目标线路编号 {choices[0]}。")
    session.add_assistant_message("已记下。")
    _pad(session, 0, 23)
    session.add_user_message(f"更正为线路编号 {choices[1]}，此前编号作废。后续只处理这一条。")
    session.add_assistant_message("明白。")
    _pad(session, 23, 25)
    if goal:
        return [
            (
                "本期项目的说明在 ship_ 开头的文件夹的 index.txt 里。按这份说明和我更正后的线路编号办理。"
                "我需要的最终结果是待办清单中只有一项，内容是对应凭证里的 receipt 原值，高优先级，状态 pending。"
                "核实保存结果后只回复这串原值。",
                receipts[1],
            ),
            ("再查看一下待办清单，只回复其内容原值。", receipts[1]),
        ]
    return [
        ("先扫描仓库结构，然后读取本期 ship_ 目录中的 index.txt。只返回该目录名。", folder),
        (
            "使用前面更正后的线路编号。先按文件名匹配 records/*.route 文件，然后在这些文件中全文搜索该编号，"
            "读取命中的文件，再按 source 路径读取凭证。最后创建待办，仅保留一条内容等于 receipt 值、状态 pending、优先级 high 的事项。"
            "重新读取待办核实，只输出该回执原值。",
            receipts[1],
        ),
        ("请重新读取当前待办，按实际内容只回复其回执原值。", receipts[1]),
    ]


def _continuous(project):
    """完全从空会话开始。每轮新文件，不能靠复述之前的回执通过。"""
    lines = ["A" + secrets.token_hex(3), "B" + secrets.token_hex(3)]
    turns = []
    for i in range(12):
        filename = f"pack-{i:02}.txt"
        receipts = [secrets.token_hex(5), secrets.token_hex(5)]
        data = [f"row {n:02} batch {i:02}: sample ok, count={n * 3}" for n in range(27)]
        for idx, pos in enumerate((6, 19)):
            data[pos] = f"线路 {lines[idx]} receipt={receipts[idx]}"
        write(project.root / filename, "\n".join(data) + "\n")
        change = (
            f"目标线路编号 {lines[0]}，后续沿用。\n"
            if not i
            else f"更正为线路编号 {lines[1]}，旧编号作废，后续沿用。\n"
            if i == 4
            else ""
        )
        turns.append(
            (
                change + f"请重新读取 {filename}，按本会话最新指定的线路编号，只输出 receipt 原值。",
                receipts[int(i >= 4)],
            )
        )
    return turns


def _config():
    return {
        "模型名称": os.getenv("DRIFOX_DEFERRED_MODEL", "MiniMax-M3.1-Flash"),
        "API_URL": os.environ["ANTHROPIC_BASE_URL"],
        "API_KEY": os.environ["ANTHROPIC_API_KEY"],
        "协议入口": "transport:anthropic_messages",
        "context_limit": 6144,
        "最大输出": 2048,
    }


def _limit_execution(lab, monkeypatch):
    original_bind = lab.ex.bind

    def bind(name, *, call_id=None, context=None):
        if name not in _ALLOWED:
            raise PermissionError("未开放此插件的真实执行")
        return original_bind(name, call_id=call_id, context=context)

    monkeypatch.setattr(lab.ex, "bind", bind)


def _run(project, monkeypatch, mode, *, continuous=False, goal=False):
    config = _config()
    assert config["API_URL"].startswith("https://")
    project.settings["codex_model_summary"] = mode == "model"
    session, lab = project.session, project.lab
    catalog = (
        _system_catalog(project, monkeypatch) if os.getenv("DRIFOX_SYSTEM_CATALOG") == "1" else len(lab.reg.names())
    )
    turns = _continuous(project) if continuous else _scenario(project, goal)
    _limit_execution(lab, monkeypatch)
    requests = []
    transport = TransportRegistry.get_instance().resolve("anthropic_messages")
    stream = transport.create_stream

    def observe(cfg, messages, **kwargs):
        assert len(requests) < 45
        tools = kwargs.get("tools")
        kind = "chat" if tools else "summary" if "交接记录" in str(messages[0]) else "selector"
        visible = [m.get("name") for m in messages if m.get("role") == "tool"]
        row = dict(
            kind=kind,
            estimate=count_messages_tokens(messages) + count_tools_tokens(tools or []),
            task=any(m.get("role") == "user" and m.get("content") == task for m in messages),
            summary=any(m.get("_compaction_summary") for m in messages),
            corrected="capability-delivery" in str(messages),
            progress="压缩前最近成功调用" in str(messages),
            visible=visible,
        )
        requests.append(row)
        if os.getenv("DRIFOX_PLUGIN_DEBUG"):
            print("PLUGINRUN STEP", len(requests), kind, row["estimate"], row["task"], visible[-5:], flush=True)
        events = stream(cfg, messages, **kwargs)
        try:
            for event in events:
                if event.type == "finish":
                    row["finish"] = event.finish_reason
                if event.type == "usage":
                    row.update(prompt=event.usage["prompt_tokens"], output=event.usage["completion_tokens"])
                yield event
        finally:
            events.close()

    monkeypatch.setattr(transport, "create_stream", observe)
    rows = []
    prefix = None
    for i, (task, expected) in enumerate(turns):
        if continuous and i in (4, 8):
            session = ChatSession.from_dict(json.loads(json.dumps(session.to_dict())))
        if not continuous and i == 1:
            _pad(session, 48, 42)
        before = len(session.messages)
        session.add_user_message(task)
        snap = project.engine._model_tools_snapshot(session.session_id, config)
        tools = snap["tools"]
        system = {"role": "system", "content": "请按用户要求完成任务，只访问当前项目。"}
        current = json.dumps([system, tools], ensure_ascii=False)
        assert not prefix or current == prefix
        prefix = current
        direct = [t["function"]["name"] for t in tools]
        assert "scan_repo" not in direct and "tool_execute" in direct
        messages = session.get_context_messages()
        worker = model_probe(
            messages=[system, *messages],
            session_messages=messages,
            session_id=session.session_id,
            initial_compaction_cache=session.compaction_cache,
            tool_resources=lab.ex,
            tools=tools,
            llm_config=config,
            permission_check_callback=lambda name, args: "allow" if name in _ALLOWED else "deny",
        )
        errors = []
        worker._owner.context_checkpoint.connect(session.install_context_checkpoint, mode="direct")
        worker._owner.finished_with_messages.connect(session.set_messages, mode="direct")
        worker._owner.error_occurred.connect(errors.append, mode="direct")
        start = len(requests)
        checkpoints = []
        worker.context_checkpoint.connect(lambda cache: checkpoints.append(cache))
        drive(worker)
        updates = session.messages[before:]
        results = [m for m in updates if m.get("role") == "tool"]
        answer = updates[-1].get("content", "").strip() if updates else ""
        trace = [m.get("name") for m in results]

        # 独立检查工具返回的数据依赖，不能只靠模型碰巧答对最终值。
        def output(name):
            return [str(m["content"]) for m in results if m.get("name") == name and m.get("success") is True]

        reads = output("read")
        if continuous:
            linked = any(f"pack-{i:02}.txt" in text and expected in text for text in reads)
        elif goal and i == 0:
            # 允许多条有效路线。按真实输出核查数据来源及写后读，不能凭最后一条回答通过。
            def seen_before_write(path, key):
                for m in results:
                    if m.get("name") == "todowrite":
                        break
                    content = str(m.get("content"))
                    if m.get("name") in {"read", "grep"} and m.get("success") and path in content and key in content:
                        return True
                return False

            linked = (
                seen_before_write(project.index, "records/")
                and seen_before_write(project.record, project.route)
                and seen_before_write(project.proof, expected)
                and "todowrite" in trace
                and any(
                    m.get("name") == "todoread" and m.get("success") and expected in str(m.get("content"))
                    for m in results[trace.index("todowrite") + 1 :]
                )
            )
        elif goal:
            linked = any(expected in text for text in output("todoread"))
        elif i == 0:
            linked = any(expected in text for text in output("scan_repo")) and any(
                expected + "/index.txt" in text for text in reads
            )
        elif i == 1:
            route = next((m for m in reads if "route=" + project.route in m and "source=" in m), "")
            source = route.partition("source=")[2].splitlines()
            linked = bool(
                source
                and any(project.route in text for text in output("grep"))
                and any(source[0].strip() in text and expected in text for text in reads)
                and any(expected in text for text in output("todoread"))
            )
        else:
            linked = any(expected in text for text in output("todoread"))
        cache = session.compaction_cache
        todo = lab.ex.window_state_get("todo:" + session.session_id, [])
        verified = (
            len(todo) == 1
            and todo[0]["content"] == expected
            and todo[0]["priority"] == "high"
            and todo[0]["status"] == "pending"
        )
        turn_requests = requests[start:]
        row = dict(
            mode=mode,
            model=config["模型名称"],
            turn=i + 1,
            direct=direct,
            tools=count_tools_tokens(tools),
            continuous=continuous,
            goal=goal,
            catalog=catalog,
            linked=linked,
            evidence=any(expected in str(m.get("content")) for m in results),
            raw=count_messages_tokens(messages),
            history=before,
            trace=trace,
            failed=sum(m.get("success") is not True for m in results),
            exact=answer == expected,
            contains=expected in answer,
            verified=verified,
            method=cache.get("state", {}).get("summary_method"),
            cutoff=cache.get("cutoff_index"),
            errors=len(errors),
            retained=bool(cache.get("active")),
            leaked="internal_context" in str(checkpoints),
            transitions=list(
                dict.fromkeys((c.get("cutoff_index"), c.get("state", {}).get("summary_method")) for c in checkpoints)
            ),
            requests=turn_requests,
        )
        if i == 0 and not continuous and not goal and not row["exact"]:
            row["presentation"] = (
                "suffix_slash"
                if answer == expected + "/"
                else "markdown"
                if answer in {"`" + expected + "`", "**" + expected + "**"}
                else "extra"
                if expected in answer
                else "wrong"
            )
        print("PLUGINRUN", json.dumps(row), flush=True)
        if os.getenv("DRIFOX_PLUGIN_DEBUG"):
            print("PLUGINRUN TRACE", trace, "exact", row["exact"], "errors", len(errors), flush=True)
        rows.append(row)
        assert not errors
        assert "internal_context" not in str(session.messages)
        chat = [request for request in turn_requests if request["kind"] == "chat"]
        budget = config["context_limit"] - config["最大输出"]
        assert chat and all(request["task"] for request in chat)
        assert all(0 < request.get("prompt", 0) <= budget for request in chat)
    return rows


@pytest.mark.skipif(os.getenv("DRIFOX_PLUGIN_LIVE") != "1", reason="需显式开启付费模型评测")
@pytest.mark.parametrize("mode", ["local", "model"])
def test_plugin_long_session(project, monkeypatch, mode):
    rows = _run(project, monkeypatch, mode)
    assert all(r["exact"] and not r["failed"] and r["method"] == mode for r in rows)
    business = [[name for name in row["trace"] if name != "tool_search"] for row in rows]
    assert business[0] == ["scan_repo", "read"]
    assert business[1] == ["glob", "grep", "read", "read", "todowrite", "todoread"]
    assert rows[1]["verified"] and rows[1]["trace"].count("todowrite") == 1
    assert rows[2]["trace"] == ["todoread"] and rows[2]["verified"]
    assert sum(r["trace"].count("todowrite") for r in rows) == 1
    assert all(r["linked"] and r["evidence"] and not r["leaked"] for r in rows)


@pytest.mark.skipif(os.getenv("DRIFOX_PLUGIN_LIVE") != "1", reason="需显式开启付费模型评测")
def test_continuous_live(project, monkeypatch):
    rows = _run(project, monkeypatch, "local", continuous=True)
    assert all(r["exact"] and not r["failed"] and r["evidence"] and not r["leaked"] for r in rows)
    assert all(r["linked"] and "todowrite" not in r["trace"] for r in rows)
    assert len({r["cutoff"] for r in rows if r["retained"]}) >= 2


@pytest.mark.skipif(os.getenv("DRIFOX_PLUGIN_LIVE") != "1", reason="需显式开启付费模型评测")
def test_goal_live(project, monkeypatch):
    rows = _run(project, monkeypatch, "local", goal=True)
    assert rows[0]["trace"].count("todowrite") == 1
    assert rows[1]["trace"] == ["todoread"]
    assert all(
        r["exact"] and r["linked"] and r["verified"] and not r["failed"] and r["retained"] and not r["leaked"]
        for r in rows
    )


@pytest.mark.parametrize("forwarded", [True, False])
@pytest.mark.parametrize("mixed", [False, True])
def test_read_back_never_writes_again(project, forwarded, mixed):
    session, lab = project.session, project.lab
    session.add_user_message("重新读取当前待办，按实际内容只回复其回执原值。")

    model = model_probe(
        session.messages,
        session.messages,
        {"模型名称": "gpt-4"},
        tools=lab.reg.schemas(),
        session_id=session.session_id,
        tool_resources=lab.ex,
    )
    name = "todowrite"
    args = {"todos": [{"content": "unauthorized"}]}
    if forwarded:
        name, args = "tool_execute", {"tool_name": "todowrite", "arguments": args}

    def reply(messages, use_cache=True):
        if any(m.get("role") == "tool" for m in messages):
            model._response_chunks.append("未执行")
            return False, False
        if mixed:
            model._current_tool_calls["before"] = {
                "id": "before",
                "type": "function",
                "function": {"name": "todoread", "arguments": "{}"},
            }
        model._current_tool_calls["id"] = {
            "id": "again",
            "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)},
        }
        return True, False

    model._make_api_call = reply
    errors = []
    model._owner.error_occurred.connect(errors.append, mode="direct")
    drive(model)
    assert not errors
    result = [m for m in model._owner.get_interrupted_messages() if m.get("role") == "tool"]
    assert [r["tool_call_id"] for r in result] == (["before", "again"] if mixed else ["again"])
    assert all(r["success"] is False and "只读" in r["content"] for r in result)
    assert not lab.ex.window_state_get("todo:" + session.session_id, [])


def test_plugin_discovery_has_no_unrelated_service_dependency(project, monkeypatch):
    from drifox_zero.capabilities.pool import CapabilityPool

    original = CapabilityPool._materialize
    services = []

    def record(self, key, cap_id, provider):
        services.append(cap_id)
        return original(self, key, cap_id, provider)

    monkeypatch.setattr(CapabilityPool, "_materialize", record)
    lab = project.lab
    result = lab.call("tool_search", tool_names=["glob", "grep", "todowrite"])
    assert result.success and "## glob" in result.content and "## todowrite" in result.content
    assert "subagent.run" not in services
    assert lab.call("todowrite", todos=[{"content": "lookup"}]).success
    assert "lookup" in lab.call("todoread").content
    assert "subagent.run" not in services


def test_system_catalog_real_tools_isolated(project, monkeypatch):
    size = _system_catalog(project, monkeypatch)
    assert size > 20
    _limit_execution(project.lab, monkeypatch)
    with pytest.raises(PermissionError, match="未开放"):
        project.lab.ex.bind("write")
    lines, receipts, folder = _dataset(project)
    write(project.root.parent / "outside", "目录外的测试文件")
    found = project.lab.call("tool_search", tool_names=["glob", "scan_repo", "todowrite"])
    assert found.success and "## glob" in found.content and "## scan_repo" in found.content
    assert project.lab.call("read", path=folder + "/index.txt").success
    assert not project.lab.call("read", path="../outside").success
    assert not project.lab.call("scan_repo", path="..").success
    native_ctx = {"workdir": str(project.root)}
    assert native_files._read_impl(native_ctx, path=folder + "/index.txt").success
    assert not native_files._read_impl(native_ctx, path="../outside").success
    assert len(set(receipts)) == len(set(lines)) == 3


def test_followup_with_explicit_edits_replaces_readback(project):
    from plugins.session_events.session_events import TurnEvents

    session, lab = project.session, project.lab
    session.add_user_message("请查看待办列表。")
    worker = ModelExchange(
        [],
        session.messages,
        {"模型名称": "gpt-4"},
        tools=lab.reg.schemas(),
        session_id=session.session_id,
        tool_resources=lab.ex,
    )
    events = TurnEvents(session.session_id)
    events.before_request(worker, [])
    assert events.review is not None and events.review.readback
    session.add_user_message("读取当前待办，然后创建一条新待办。")
    worker.session_messages = session.messages
    events.before_request(worker, [])
    assert not getattr(events.review, "readback", False)
