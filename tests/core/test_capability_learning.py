"""检索与执行串联，所有观测来自隔离数据目录和真实执行器。"""

import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import plugins.tool_runtime.toolkit
from plugins.tool_runtime.runtime import capability_learning as learning
from drifox_zero import sdk
from plugins.tool_runtime.loaders.plugin_tool_loader import _PluginRegistryProxy
from plugins.tool_runtime.toolkit.registry import ToolRegistry
from plugins.foundation.utils.config import Settings
from plugins.assistant_hub.tools import tool_search_tools as search
from tests.core.test_tool_executor_plugin_dispatch import _new_executor


@pytest.fixture
def lab(tmp_path, monkeypatch):
    cfg = SimpleNamespace(ai_capability_management=SimpleNamespace(value=True))
    monkeypatch.setattr(Settings, "get_instance", lambda: cfg)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(plugins.tool_runtime.toolkit, "_plugin_tools_loaded", True)
    reg = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", reg)
    monkeypatch.setattr(search, "ToolRegistry", ToolRegistry, raising=False)
    monkeypatch.setattr(search, "normalize_tool_name", lambda s: s)
    search.register(_PluginRegistryProxy(reg, "assistant_hub"))
    state = SimpleNamespace(reg=reg, setting=cfg.ai_capability_management, failed=set(), calls=[], denied=set())
    state.ex = _new_executor()
    state.ex._denied_tools_for_call = lambda *a: state.denied

    def add(name, desc, impl=None):
        def run(tool_ctx, **kw):
            state.calls.append(name)
            return sdk.ToolResult(name not in state.failed, content="sensitive-result")

        fn = {"name": name, "description": desc, "parameters": {"type": "object"}}
        assert reg.register(
            name,
            {"type": "function", "function": fn},
            impl=impl or run,
            description=desc,
            danger="safe",
            source="plugin:test",
        )

    def turn(sid="session-A", agent="assistant"):
        state.ctx = {
            "session_id": sid,
            "agent_name": agent,
            "_session_events": SimpleNamespace(sid=sid, state={}, closed=False),
        }

    def call(tool, **args):
        return state.ex.execute(tool, args, hook_context=state.ctx)

    def discover(*queries, **kw):
        result = call("tool_search", mode="discover", queries=list(queries), **kw)
        assert result.success, result.error
        return result.content

    def latest_sample():
        with closing(sqlite3.connect(state.path)) as db:
            return json.loads(db.execute("SELECT sample FROM observations ORDER BY id DESC LIMIT 1").fetchone()[0])

    state.latest_sample = latest_sample
    state.add = add
    state.turn = turn
    state.call = call
    state.search = discover
    state.path = learning._db_path()
    turn()
    yield state
    search._local_index.cache_clear()
    search._dynamic_index.cache_clear()


def test_semantic_cold_start_without_lexical_overlap(lab):
    lab.setting.value = False
    lab.add("notes", "Meeting minutes")
    lab.add("planner", "Extract action items")
    lab.add("costs", "Find invoices")
    lab.add("charting", "Build charts and visualizations")
    lab.add("transcribe", "Speech to text")
    page = lab.search("把会上讨论的内容整理好", "列出每个人接下来需要做的事", top_k=2)
    assert page.index("[工具] notes") < page.index("[工具] planner")
    assert "costs" in lab.search("帮我找报销凭证")
    assert "transcribe" in lab.search("将录音转成文字")
    assert lab.calls == [] and not lab.path.exists()


def test_success_changes_ranking_and_failure_suppresses_recipe(lab):
    lab.add("old", "查询销售额")
    lab.add("new", "查询销售额")
    lab.add("render", "生成周报")
    queries = ["查询销售额", "生成周报"]
    assert "old" in lab.search(*queries, top_k=2)
    first = lab.search(*queries)
    assert "★" not in first
    assert lab.call("tool_search", tool_names=["new"]).success
    assert lab.call("new", token="sensitive-argument").success
    assert lab.call("render").success
    lab.turn("session-B")
    page = lab.search("上周卖了多少", "生成周报", top_k=2)
    assert "★ [工具] new" in page and "★ [工具] render" in page
    assert page.index("new") < page.index("render")
    assert lab.calls == ["new", "render"]
    compact = lab.search("查询销售额生成周报")
    assert "★1 [工具] new" in compact and "★2 [工具] render" in compact
    assert "★" not in lab.search("生成周报")
    lab.search(*queries)
    lab.failed.add("new")
    assert not lab.call("new").success
    assert "★" not in lab.search(*queries)
    assert not lab.call("new").success
    assert "[工具] old" in lab.search(*queries, top_k=2)
    assert "new" in lab.search("new", top_k=1)


def test_scopes_and_visibility_and_replacement(lab):
    lab.add("fetch", "查询发票")
    lab.add("push", "发送邮件")
    queries = ["查询发票", "发送邮件"]
    lab.search(*queries)
    lab.call("fetch")
    lab.call("push")
    lab.turn()
    assert "★" in lab.search(*queries)
    lab.ex._workdir = "/other"
    assert "★" not in lab.search(*queries)
    lab.ex._workdir = "/wd"
    lab.turn(agent="other")
    assert "★" not in lab.search(*queries)
    lab.turn()
    lab.denied.add("push")
    result = lab.search(*queries)
    assert "★" not in result and "push" not in result
    lab.denied.clear()
    lab.reg.unregister("push")
    assert "push" not in lab.search(*queries)
    lab.add("push", "重新发送邮件")
    assert "★" not in lab.search(*queries)


def test_repeated_similar_queries_do_not_share_unrelated_evidence(lab):
    lab.add("first", "查询工单和发票")
    lab.add("second", "查询工单和发票")
    for _ in range(2):
        lab.search("查询发票")
        lab.call("second")
    assert "second" in lab.search("查询发票", top_k=1)
    assert "first" in lab.search("查询工单", top_k=1)
    lab.setting.value = False
    assert "first" in lab.search("查询发票", top_k=1)


def test_only_actual_invocations_in_same_turn_and_order(lab):
    lab.add("fetch", "查询发票")
    lab.add("push", "发送邮件")
    queries = ["查询发票", "发送邮件"]
    lab.search(*queries)
    lab.turn()
    lab.call("fetch")
    lab.call("push")
    assert not lab.path.exists()
    lab.search(*queries)
    lab.call("push")
    lab.call("fetch")
    assert "★" not in lab.search(*queries)
    lab.search(*queries)
    lab.call("fetch")
    lab.turn()
    lab.call("push")
    assert "★" not in lab.search(*queries)


def test_opt_out_cancellation_and_privacy(lab):
    lab.add("fetch", "查询发票")
    lab.setting.value = False
    lab.search("查询发票")
    lab.call("fetch")
    assert not lab.path.exists()
    lab.setting.value = True
    lab.search("查询发票")
    lab.ctx["_cancelled"] = lambda: True
    lab.call("fetch")
    assert not lab.path.exists()
    lab.turn()
    lab.search("查询发票 sensitive-query")
    lab.call("fetch", token="sensitive-argument")
    raw = lab.path.read_bytes()
    assert b"sensitive" not in raw and b"session-A" not in raw and b"/wd" not in raw
    assert "查询发票".encode() not in raw
    assert lab.calls == ["fetch"] * 3


def test_storage_failure_is_not_tool_failure(lab, monkeypatch):
    lab.add("fetch", "查询发票")
    lab.search("查询发票")
    monkeypatch.setattr(learning, "_store", Mock(side_effect=sqlite3.OperationalError("locked")))
    assert lab.call("fetch").success
    monkeypatch.setattr(learning, "_history", Mock(side_effect=sqlite3.DatabaseError("corrupt")))
    assert "fetch" in lab.search("查询发票")


def test_mcp_and_skill_reuse_requires_live_routes(lab, monkeypatch):
    from plugins.tool_runtime.toolkit.mcp_tools import MCPClientManager

    lab.add("skill", "加载技能")
    monkeypatch.setattr(
        sdk,
        "get_local_skills",
        lambda project_dir: [{"name": "weekly", "qualified_name": "office:weekly", "description": "汇总团队周报"}],
    )
    mcp = Mock(is_connected=True)
    name = "mcp__office__sales"
    mcp.get_tool_schemas.return_value = [{"function": {"name": name, "description": "查询销售额"}}]
    mcp.call_tool_sync.return_value = sdk.ToolResult(True, content="secret")
    monkeypatch.setattr(MCPClientManager, "get_instance", lambda: mcp)
    lab.ex._builtin_tools.mcp_manager = mcp
    steps = ["查询销售额", "汇总团队周报"]
    assert name in lab.search(*steps)
    assert lab.call(name).success
    assert lab.call("skill", name="office:weekly").success
    lab.turn()
    page = lab.search(*steps)
    assert "★ [MCP]" in page and "★ [技能]" in page
    assert "secret" not in page
    mcp.call_tool_sync.side_effect = TimeoutError
    assert not lab.call(name).success
    assert "★" not in lab.search(*steps)
    mcp.get_tool_schemas.return_value = []
    assert name not in lab.search(*steps)


def test_learned_vocabulary_can_recall_missing_metadata(lab):
    # “紫色灯塔”是新项目的私有代号，不在工具元数据里。
    lab.add("alpha", "处理遥测")
    lab.search("紫色灯塔遥测")
    lab.call("alpha")
    assert "alpha" in lab.search("紫色灯塔")
    assert "alpha" not in lab.search("向日葵")
    lab.turn(agent="someone_else")
    assert "alpha" not in lab.search("紫色灯塔")


def test_failure_recovery_and_bounded_history(lab, monkeypatch):
    from time import time

    now = time()
    monkeypatch.setattr(learning, "_LIMIT", 4)
    lab.add("fetch", "查询发票")
    lab.add("send_report", "发送邮件")
    for ok in (True, False, True):
        lab.search("查询发票", "发送邮件")
        lab.failed = set() if ok else {"send_report"}
        lab.call("fetch")
        lab.call("send_report")
        assert ("★" in lab.search("查询发票", "发送邮件")) == ok
    db = sqlite3.connect(lab.path)
    try:
        assert db.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 4
    finally:
        db.close()
    monkeypatch.setattr(
        learning, "time", SimpleNamespace(time=lambda: now + 31 * 86400, monotonic=learning.time.monotonic)
    )
    assert "★" not in lab.search("查询发票", "发送邮件")


def test_temp_and_denied_sessions_do_not_learn(lab):
    lab.ex._backend = SimpleNamespace(
        get_session_workdir=lambda sid: "/wd",
        get_current_session=lambda sid: SimpleNamespace(is_temp=True),
        hook_manager=None,
    )
    lab.add("fetch", "查询发票")
    assert "fetch" in lab.search("查询发票")
    assert lab.call("fetch").success and not lab.path.exists()
    lab.ex._backend = None
    lab.denied.add("manage_capabilities")
    assert "fetch" in lab.search("查询发票")
    assert lab.call("fetch").success and not lab.path.exists()


def test_feedback_does_not_inflate_context(lab):
    for i in range(8):
        lab.add(f"entry{i}" + "a" * 140, f"查询记录{i}" + "内容" * 200)
    queries = [f"entry{i}" + "a" * 140 for i in range(8)]
    initial = lab.search(*queries)
    for name in queries:
        assert lab.call(name).success
    page = lab.search(*queries)
    assert "★" in page and len(page) <= 2400
    assert len(page) - len(initial) <= 64
    assert "sensitive-result" not in page and "sensitive-argument" not in page


def test_encoder_failure_falls_back_to_intents(lab, monkeypatch, tmp_path):
    monkeypatch.setenv("DRIFOX_CAPABILITY_ENCODER", str(tmp_path / "missing"))
    lab.add("minutes", "Meeting minutes")
    assert "minutes" in lab.search("会后整理")


def test_parallel_completion_is_not_an_ordered_workflow(lab):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    started = Event()
    release = Event()

    def wait_for_release(tool_ctx):
        started.set()
        assert release.wait(5)
        return sdk.ToolResult(True, content="done")

    lab.add("fetch", "查询发票", wait_for_release)
    lab.add("deliver", "发送邮件")
    lab.search("查询发票", "发送邮件")
    with ThreadPoolExecutor(max_workers=2) as pool:
        future = pool.submit(lab.call, "fetch")
        try:
            assert started.wait(5)
            assert lab.call("deliver").success
        finally:
            release.set()
        assert future.result(timeout=5).success
    assert "★" not in lab.search("查询发票", "发送邮件")


def test_failure_then_replacement_in_same_step_records_correct_chain(lab):
    lab.add("a", "查询发票")
    lab.add("b", "查询发票")
    lab.add("c", "发送邮件")
    lab.failed.add("a")
    lab.search("查询发票", "发送邮件")
    assert not lab.call("a").success
    assert lab.call("b").success and lab.call("c").success
    page = lab.search("查询发票", "发送邮件")
    assert "★ [工具] b " in page and "★ [工具] c " in page and "★ [工具] a " not in page
