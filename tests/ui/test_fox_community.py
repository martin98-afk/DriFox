"""使用指定的 DriFoxPlugins 源码运行离屏联调，插件数据与网络请求均隔离。"""

import importlib
import json
import os
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from drifox_zero import sdk
from drifox_zero.capabilities.catalog import expand
from drifox_zero.distribution import primary_surface
from drifox_zero.loaders import service_loader
from fox_runtime.adaptive import AdaptiveAudit
from plugins.conversation_engine.contracts.agent_runtime import AgentStep
from plugins.conversation_engine.core.conversation.stack_factory import ConversationStackImpl
from plugins.conversation_engine.core.workers.chat_worker import OpenAIChatWorker
from plugins.foundation.utils.config import Settings
from tests.plugins.test_fox_services import NAME, PATH, PREFIX, make_turn, services as services

pytestmark = pytest.mark.ui


@pytest.fixture
def community_plugins(monkeypatch):
    folder = os.environ.get("DRIFOX_COMMUNITY_SOURCE")
    if not folder:
        pytest.skip("设置 DRIFOX_COMMUNITY_SOURCE 指向待测的 DriFoxPlugins 源码仓库")
    root = Path(folder).resolve() / "plugins"
    assert (root / "context-insight").is_dir()
    monkeypatch.syspath_prepend(str(root))
    return root


def test_local_clients(services, community_plugins, monkeypatch, qtbot, tmp_path):
    driver, _, _, unload, registry = services
    base = community_plugins
    # 使用桌面服务入口取代独立测试的 default 入口，各消费方按实际清单创建能力池。
    unload()
    plugin = SimpleNamespace(
        name=NAME, path=PATH, manifest=json.loads((PATH / ".drifox-plugin/plugin.json").read_bytes())
    )
    assert primary_surface() == "ui"

    def declared(name, **kwargs):
        path = PATH if name == NAME else base / name
        return expand(json.loads((path / ".drifox-plugin/plugin.json").read_bytes())["capabilities"])

    monkeypatch.setattr(registry, "resolve_declared", declared)
    service_loader._load(registry, plugin)

    def get_pool(plugin, surface="ui"):
        return registry.build_pool(plugin=plugin, host=None, surface=surface)

    context = get_pool("context-insight")
    usage = get_pool("token-usage")
    goal_pool = get_pool("goal", "ui")
    assert PREFIX + "context" in context and PREFIX + "totals" not in context
    assert PREFIX + "totals" in usage and PREFIX + "summary" in goal_pool

    def caps_for(key, plugin="", surface=""):
        if key == "storage.data_dir":
            return tmp_path
        return get_pool(plugin, surface)[key]

    monkeypatch.setitem(vars(sdk), "caps_for", caps_for)
    monkeypatch.setitem(
        driver.run.__func__.__globals__,
        "caps_for",
        lambda cap, **_: get_pool("fox-runtime")[cap] if cap.startswith(PREFIX) else None,
    )

    def infer():
        assert isinstance(turn.audit, AdaptiveAudit)
        turn.audit.project("send", [], [("user", "", "private", 127)], [], policy="private")
        turn.audit.reused("c1")
        turn.audit.observe("c1", "write", "secret", "secret", True, True, "")
        return AgentStep("answer")

    turn = make_turn("s", infer=infer)
    driver.run(turn)
    mod = importlib.import_module("context-insight.ui.panel")
    analyzer = importlib.import_module("context-insight.ui.analyzer")
    importlib.import_module("context-insight.ui.plugin_config").set_data_root(tmp_path)
    panel = mod.ContextPanel()
    qtbot.addWidget(panel)
    panel._ctx = {"session_id": "s", "capabilities": context}
    sample = analyzer.analyze_session(analyzer.SessionMeta("s"), [{"role": "user", "content": "hi"}])
    panel._on_analysis(sample)
    assert "127 tokens" in panel._summary.text(), panel._summary.text()
    assert "127 tokens" in panel._summary.toolTip()
    assert not panel._fox_context("other")
    renderer = importlib.import_module("token-usage.ui.render")
    importlib.import_module("token-usage.ui.collector")
    data = {"daily": {date.today().isoformat(): [100, 50, 1]}, "sessions": 1}
    html = renderer.render_html({"capabilities": usage}, data)
    assert "复用读取 1 次" in html and "150" in html
    assert "复用读取 1 次" in renderer.render_html({}, data)
    assert "复用读取" not in renderer.render_html({"capabilities": {}}, data)
    goal = importlib.import_module("goal.runtime")
    importlib.import_module("goal.tools.goal_tools")
    state, _ = goal.command("s", "示例")
    state["turns"] = 1
    assert "1 条核验回执" in goal.describe(state)
    companion = importlib.import_module("chat-companion.ui.activity")
    assert "1 条核验回执" in companion.runtime_hint("s")
    assert not companion.runtime_hint("other")
    pack = importlib.import_module("diagnostics-pack.drifox_diag_pack.collect")
    assert "正常完成 1 轮" in pack.collect_system_info(tmp_path)
    studio = importlib.import_module("pixel-team-studio.ui.widgets")
    assert "Fox" in studio._member_activity("s") and not studio._member_activity("other")
    unload()
    assert not companion.runtime_hint("s")
    assert not studio._member_activity("s")
    assert "Fox 本次加载" not in pack.collect_system_info(tmp_path)
    assert "Fox" not in goal.describe(state)
    html = renderer.render_html({"capabilities": usage}, data)
    assert "复用读取" not in html and "150" in html
    panel._on_analysis(sample)
    assert "Fox" not in panel._summary.text()
    assert not panel._summary.toolTip()


def test_market_workers(community_plugins, monkeypatch, qtbot):
    for name in ("autoloop", "taskboard"):
        monkeypatch.syspath_prepend(str(community_plugins / name))
    auto = importlib.import_module("autoloop_core.worker")
    tasks = importlib.import_module("taskboard_core.worker")
    policy = importlib.import_module("hook_policies.taskboard_skip_stop")
    assert policy.TaskboardSkipStopHookPolicy.id == tasks.TASKBOARD_HOOK_POLICY_ID
    stack = ConversationStackImpl()

    def model():
        return {"模型名称": "local-test"}

    schema = [{"type": "function", "function": {"name": n}} for n in ("read", "question")]
    worker = auto.AutoLoopWorker()
    worker.configure(auto.AutoLoopConfig(), model, None, schema, lambda n: "", conversation_stack=stack)
    assert worker._configure_tools_for_phase(schema) == [schema[0]]
    task = tasks.TaskWorker()
    from plugins.conversation_engine.core.conversation.agent import AgentManager

    caps = {
        "model.config": model,
        "engine.stack": lambda: stack,
        "agent.read": AgentManager.get_instance(),
        "model.schema": lambda name: schema,
        "tool.execute": lambda: None,
    }
    manifest = json.loads((community_plugins / "taskboard/.drifox-plugin/plugin.json").read_bytes())
    assert caps.keys() <= set(manifest["capabilities"])
    task.configure(SimpleNamespace(id="T"), tasks.COLUMNS[0], caps)
    assert task._tools_schema == schema
    seen = []

    def reply(w, messages, use_cache):
        seen.append((w.agent_runtime.id, w.runtime_isolated, w.runtime_temporary, w._hook_policy_id))
        w._response_chunks.append("ok")
        w._response_content_blocks.append({"type": "text", "text": "ok"})
        return False, False

    monkeypatch.setattr(OpenAIChatWorker, "_make_api_call", reply)
    for selected in ("fox-runtime", "builtin"):
        monkeypatch.setattr(Settings.get_instance().llm_agent_runtime, "value", selected)
        for instance, hook in [(worker, None), (task, "taskboard_skip_stop")]:
            executor = instance._conversation_executor
            executor._core.session_manager.create_new_session()
            messages = [{"role": "user", "content": "start"}]
            results = []
            assert executor.execute(messages, model(), [], callbacks={"finished": results.append}, direct_signals=True)
            qtbot.waitUntil(lambda: bool(results) and not executor.is_streaming, timeout=8000)
            assert results == ["ok"] and seen[-1] == ("fox-runtime", True, True, hook)
            executor.cleanup()
