"""上下文扩展的阶段、回读、缓存与预览回归。"""

from copy import deepcopy
from importlib import import_module

import pytest

from plugins.context_pipeline.core.context.pipeline import ContextPipeline
from plugins.model_backend.inference.request import RequestContext
from plugins.context_pipeline.core.context.view import ContextView
from plugins.context_pipeline.registries.context_policy_registry import ContextPolicyRegistry, PipelineLayout


@pytest.fixture
def registry(monkeypatch):
    reg = ContextPolicyRegistry()
    monkeypatch.setattr(ContextPolicyRegistry, "get_instance", staticmethod(lambda: reg))
    for name in ("sensitive_text", "tool_repeat", "task_state", "tool_excerpt"):
        module = import_module(f"plugins.system-context.context_tiers.{name}")
        module.register({"context.tier.register": reg.register})
    assert not reg.resolve_chain("send") and not reg.resolve_chain("ingest")
    reg._layout = PipelineLayout(order=tuple(reversed(reg.tiers())))
    return reg


def add_compression(registry, monkeypatch):
    for name in ("context_tiers.codex_compact", "context_tiers.codex_normalize", "budget_resolvers.codex"):
        module = import_module(f"plugins.system-context.{name}")
        if hasattr(module, "caps_for"):
            monkeypatch.setattr(module, "caps_for", lambda *a, **kw: lambda: {"codex_model_summary": True})
        module.register({"context.tier.register": registry.register, "context.budget.register": registry.register})


def test_references_only_visible_earlier_identical_results(registry):
    messages = registry.tiers()["tool_repeat"].preview_sample("send")["messages"]
    original = deepcopy(messages)
    pipeline = ContextPipeline(registry)
    early = pipeline.project_for_send(messages[:2], {}).messages
    result = pipeline.project_for_send(messages, {}).messages
    assert messages == original and result[:2] == early
    assert "first" in result[2]["content"] and result[2]["tool_call_id"] == "again"
    assert result[3] == messages[3]
    assert pipeline.filter_request(messages, {}) == result == pipeline.project_for_ui(messages, {}).messages
    assert pipeline.filter_request(messages[2:], {}) == messages[2:]
    for field in ({"name": "other"}, {"success": False}, {"content": messages[1]["content"] + " "}):
        changed = [messages[1], {**messages[2], **field}]
        assert pipeline.filter_request(changed, {}) == changed


def test_excerpt_round_trip_and_failed_write(registry, tmp_path, monkeypatch):
    from plugins.tool_backend.execution.tool_result_persister import ToolResultPersister

    tier = registry.tiers()["tool_excerpt"]
    raw = tier.preview_sample("ingest")["messages"]
    raw[0]["content"] += "\r\nend  "
    view = ContextView(raw, stage="ingest", session_id="sample", artifact_root=tmp_path)
    result = tier.apply(view).messages[0]["content"]
    assert "ERROR unexpected" in result and "WARNING invalid" in result and "src/parser.py:86" in result
    path = next(tmp_path.rglob("*.txt"))
    assert str(path) in result and path.read_bytes() == raw[0]["content"].encode()

    def failed(*args, **kwargs):
        raise OSError

    monkeypatch.setattr(ToolResultPersister, "persist_original", failed)
    assert tier.apply(view).messages == raw


def test_mask_and_preserve_prefix(registry):
    secret = "DEMO_only_12345678"
    raw = [
        {"role": "system", "content": "token=" + secret},
        {
            "role": "user",
            "content": [{"type": "text", "text": "Bearer " + secret}],
            "params": {"input": ("file", "password=" + secret)},
        },
        {"role": "assistant", "tool_calls": [{"id": "a", "function": {"arguments": '{"api_key":"' + secret + '"}'}}]},
        {"role": "tool", "name": "read", "tool_call_id": "a", "content": "API_KEY=" + secret},
    ]
    before = deepcopy(raw)
    pipeline = ContextPipeline(registry)
    filtered = pipeline.filter_request(raw, {})
    assert secret not in str(filtered) and before == raw
    assert pipeline.filter_request(filtered, {}) == filtered
    assert pipeline.filter_request(raw + [{"role": "user", "content": "普通文本"}], {})[:-1] == filtered
    assert registry.tiers()["sensitive_text"].review_input("token 计数 123456789") == "token 计数 123456789"


def test_summary_and_checkpoint_replay(registry, monkeypatch):
    add_compression(registry, monkeypatch)
    config = {"context_limit": 8192}
    raw = registry.tiers()["task_state"].preview_sample("send")["messages"]
    raw[0]["content"] += "\n待办：旧事项\n已完成：旧事项\napi_key=demo_sensitive_token"
    ctx = RequestContext()
    calls = []

    def summarize(req):
        calls.append(req)
        return "摘要内容。" * 60

    result = ctx.project(raw, config, [], summarize)
    assert calls and "demo_sensitive_token" not in str(calls) + str(result)
    summary = next(m["content"] for m in result if m.get("_compaction_summary"))
    assert "用户确认：保留旧接口" in summary and "待办：补回归测试" in summary
    assert "旧事项" not in summary.split("摘要内容")[0]
    again = ctx.project(raw + [{"role": "user", "content": "继续"}], config, [], summarize)
    assert again[:-1] == result


@pytest.mark.parametrize("key", ["task_state", "tool_repeat", "sensitive_text", "tool_excerpt"])
def test_samples_actually_trigger(key, registry, monkeypatch, tmp_path):
    from plugins.qt_frontend.widgets.cards.settings.context_pipeline_page import ContextPipelinePage

    add_compression(registry, monkeypatch)
    page = ContextPipelinePage.__new__(ContextPipelinePage)
    page.__dict__.update(
        registry=registry,
        selected_tier=key,
        stage="ingest" if key == "tool_excerpt" else "send",
        _llm_config=lambda: {"context_limit": 200000},
        _new_preview_artifact_root=lambda: tmp_path,
        _sample_context=lambda: ("", [{"role": "user", "content": "default"}]),
    )
    plan = registry.describe(page.stage)
    preview = page._project_sample(plan)
    assert preview["selected_changes"] and "插件样例" in preview["sample_note"]
    page._sample_choice = "system"
    assert not page._project_sample(plan)["selected_changes"]
    tier = registry.tiers()[key]
    monkeypatch.setattr(tier, "preview_sample", lambda stage: {})
    page._sample_choice = "auto"
    assert "已使用系统样例" in page._project_sample(plan)["sample_note"]


def test_task_state_requires_compression(registry):
    assert "请先启用" in registry.describe("send").inactive["task_state"]


def test_real_grep_format(registry, tmp_path):
    tier = registry.tiers()["tool_excerpt"]
    content = "匹配文件: src/utils.py [ref=demo]\n" + "\n".join(
        f"{i}:def fn_{i}(request, context):" for i in range(200)
    )
    view = ContextView([{"role": "tool", "name": "grep", "content": content}], stage="ingest", artifact_root=tmp_path)
    out = tier.apply(view).messages[0]["content"]
    assert "src/utils.py [ref=demo]" in out and "1:def fn_1" in out and "199:def fn_199" not in out


def test_session_retains_masked_checkpoint_until_edit(registry, monkeypatch):
    from plugins.session_backend.core.conversation.chat_session import ChatSession

    add_compression(registry, monkeypatch)
    raw = registry.tiers()["task_state"].preview_sample("send")["messages"]
    raw[0]["content"] += "\napi_key=demo_sensitive_token"
    session = ChatSession(messages=raw)
    config = {"context_limit": 8192}
    first = RequestContext().project(session.messages, config, [], lambda _: "", session.install_context_checkpoint)
    assert "demo_sensitive_token" not in str(session.compaction_cache)
    session.set_messages([*session.messages, {"role": "assistant", "content": "ok"}])
    loaded = ChatSession.from_dict(session.to_dict())
    assert loaded.compaction_cache["active"]
    again = RequestContext(loaded.compaction_cache).project(
        loaded.messages, config, [], lambda _: pytest.fail("重复摘要")
    )
    assert again[:-1] == first
    loaded.set_messages([{"role": "user", "content": "edited"}, *loaded.messages[1:]])
    assert not loaded.compaction_cache["active"]


@pytest.mark.parametrize("responses", [True, False])
def test_actual_wire_prefix_after_append(registry, responses):
    import orjson
    from plugins.model_backend.contracts.message_serializer import SerializeContext
    from plugins.model_backend.contracts.model_adapter import ProtocolFlags

    raw = registry.tiers()["tool_repeat"].preview_sample("send")["messages"]
    raw.insert(0, {"role": "user", "content": "api_key=demo_sensitive_token"})
    serializer = import_module("plugins.system-serializers.serializers.openai").OpenAIChatSerializer()
    config = SerializeContext(flags=ProtocolFlags(use_responses_api=responses))

    def wire(history):
        projected = ContextPipeline(registry).filter_request(history, {})
        output = serializer.serialize(projected, config)
        return output.input_items if responses else output.messages

    first = wire(raw)
    replay = wire([*raw, {"role": "assistant", "content": "done"}, {"role": "user", "content": "continue"}])
    assert "demo_sensitive_token" not in str(first) and "重复结果" in str(first)
    assert orjson.dumps(first) == orjson.dumps(replay[: len(first)])


def test_review_cancel_keeps_input(registry, monkeypatch):
    from unittest.mock import MagicMock
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
    from plugins.qt_frontend.widgets import context_review

    box = MagicMock()
    monkeypatch.setattr(context_review, "QMessageBox", box)
    host = MagicMock(_is_destroyed=False, _is_streaming=False, _deferred_send_pending=0)
    host.input_area.toPlainText.return_value = "api_key=demo_sensitive_token"
    OpenAIChatToolWindow._on_send_clicked(host)
    details = box.return_value.setDetailedText.call_args.args[0]
    assert "已遮蔽" in details and "demo_sensitive_token" not in details
    host._record_input_history.assert_not_called()
    host._clear_input_area.assert_not_called()
    host.input_area.toggle_send_button.assert_called_once_with(True)


def test_worker_filters_latest_input_and_tool_continuation(registry, monkeypatch):
    import queue
    from types import SimpleNamespace
    from tests.core.test_retry_interject_abort import _make_worker
    from typing import Any

    worker: Any = _make_worker(None, queue.Queue(), monkeypatch)
    worker._serialize_for_api = lambda messages: SimpleNamespace(messages=messages)
    sent = []

    def stream(config, messages, **kwargs):
        sent.append((messages, kwargs["api_messages"]))
        return iter([])

    worker._chat_transport.create_stream = stream
    raw = [{"role": "user", "content": "password=demo_sensitive_token"}]
    worker._api_messages_cache = deepcopy(raw)
    worker._make_api_call(raw)
    raw.append({"role": "tool", "tool_call_id": "result", "content": "Bearer demo_sensitive_token"})
    worker._make_api_call(raw)
    assert len(sent) == 2 and "demo_sensitive_token" not in str(sent)
    assert "demo_sensitive_token" in str(raw)


def test_custom_text_sample_and_error_isolation(registry, monkeypatch):
    from plugins.qt_frontend.widgets.cards.settings.context_pipeline_page import ContextPipelinePage

    tier = registry.tiers()["sensitive_text"]
    monkeypatch.setattr(tier, "preview_sample", "password=example_123!")
    page = ContextPipelinePage.__new__(ContextPipelinePage)
    page.__dict__.update(
        registry=registry,
        selected_tier=tier.id,
        stage="send",
        _llm_config=lambda: {},
        _sample_context=lambda: ("", [{"role": "user", "content": "fallback"}]),
    )
    plan = registry.describe("send")
    assert page._project_sample(plan)["selected_changes"]

    def broken(stage):
        raise ValueError("不应进入页面")

    monkeypatch.setattr(tier, "preview_sample", broken)
    assert "已使用系统样例" in page._project_sample(plan)["sample_note"]
    monkeypatch.setattr(tier, "apply", broken)
    with pytest.raises(RuntimeError, match="已中止"):
        ContextPipeline(registry).filter_request([{"role": "user", "content": "password=example_123!"}], {})


def test_draft_preview_follows_step_and_keeps_sample_for_comparison(registry, monkeypatch):
    from plugins.qt_frontend.dependencies import context_editor
    from plugins.qt_frontend.widgets.cards.settings.context_pipeline_page import ContextPipelinePage

    page = ContextPipelinePage.__new__(ContextPipelinePage)
    page.__dict__.update(
        stage="send",
        page="steps",
        registry=context_editor,
        draft=PipelineLayout(),
        selected_tier="",
        selected_group="",
        _message="",
        _saved_values={},
        _draft_values={},
        _view=None,
        _llm_config=lambda: {"context_limit": 8192},
        _threshold_groups=lambda: [],
        _unregistered_context_modules=lambda *args: [],
        _display_labels=lambda plan: {},
        _sample_context=lambda: ("", [{"role": "user", "content": "fallback"}]),
    )
    before = page._state()
    items = before["stages"][1]["items"]
    assert not any(m["active"] for m in items)
    assert not next(m["can_add"] for m in items if m["id"] == "task_state")
    page._action("toggle:sensitive_text")
    page._action("toggle:tool_repeat")
    assert "重复工具结果折叠" in page._state()["preview"]["sample_note"]
    page._action("select:")
    whole = page._state()["preview"]
    assert "重复工具结果折叠" in whole["sample_note"] and whole["selected_changes"]
    page._action("jump:tool_repeat")
    assert page._state()["preview"]["sample_note"] == whole["sample_note"]
    page._action("select:sensitive_text")
    assert "敏感信息" in page._state()["preview"]["sample_note"]
    page._write_value("preview_sample", '"system"')
    assert not page._state()["preview"]["selected_changes"]
    page._action("toggle:sensitive_text")
    assert "sensitive_text" in page.draft.excluded


def test_existing_steps_have_working_samples(registry, monkeypatch, tmp_path):
    from plugins.qt_frontend.widgets.cards.settings.context_pipeline_page import ContextPipelinePage

    add_compression(registry, monkeypatch)
    for name in ("tool_offload", "tool_shape"):
        import_module(f"plugins.system-context.context_tiers.{name}").register({"context.tier.register": registry.register})
    page = ContextPipelinePage.__new__(ContextPipelinePage)
    page.__dict__.update(
        stage="ingest",
        page="steps",
        registry=registry,
        draft=registry.layout,
        selected_tier="",
        _llm_config=lambda: {"context_limit": 200000},
        _new_preview_artifact_root=lambda: tmp_path,
    )
    for key in ["tool_result_shape", "codex_tool_output", "codex_compact"]:
        if key == "codex_tool_output":
            import_module("plugins.system-context.context_tiers.codex_tool_output").register({"context.tier.register": registry.register})
        page.stage = "send" if key == "codex_compact" else "ingest"
        page.selected_tier = key
        preview = page._project_sample(registry.describe(page.stage))
        assert preview["selected_changes"], (key, preview["metrics"])


def test_task_state_respects_decision_author_and_checkboxes():
    extract = import_module("plugins.system-context.context_tiers.task_state")._extract
    state = extract(
        [
            {"role": "user", "content": "我希望恢复搜索\n我决定保留旧接口\n- [ ] 写文档\n- [ ] 补测试"},
            {"role": "assistant", "content": "决策：删除旧接口\n- [x] 写文档\n~~~\n待办：示例\n~~~"},
            {"role": "tool", "content": "已确认：替换全部"},
        ]
    )
    assert state == ["目标：恢复搜索", "用户确认：保留旧接口", "待办：补测试"]


def test_log_excerpt_can_move_after_join_and_persist_order(registry, monkeypatch, tmp_path):
    from unittest.mock import MagicMock

    from plugins.extension_host.managers.plugin_config_store import PluginConfigStore
    from plugins.qt_frontend.widgets.cards.settings.context_pipeline_page import ContextPipelinePage

    for name in ("tool_normalize", "tool_shape", "tool_offload"):
        import_module(f"plugins.system-context.context_tiers.{name}").register({"context.tier.register": registry.register})
    import_module("plugins.system-context.context_tiers.codex_tool_output").register({"context.tier.register": registry.register})
    others = ("codex_tool_output", "tool_result_shape", "tool_normalize", "tool_offload")
    page = ContextPipelinePage.__new__(ContextPipelinePage)
    page.__dict__.update(
        registry=registry,
        draft=PipelineLayout(order=others),
        stage="ingest",
        _draft_values={},
        _saved_values={},
        _reorder_refresh_timer=MagicMock(),
        _update_js=lambda: None,
        _llm_config=lambda: {"context_limit": 8192},
        _new_preview_artifact_root=lambda: tmp_path,
    )

    def order():
        return tuple(t.id for t in registry.describe("ingest", page.draft).chain)

    page._action("toggle:tool_excerpt")
    assert order() == ("tool_excerpt", *others)
    from plugins.qt_frontend.dependencies import context_editor

    rows = context_editor.stage_rows("ingest", page.draft)
    assert rows[0]["can_down"] and rows[1]["can_up"] and not rows[0]["can_up"]
    before = page.draft
    for invalid in [order()[:-1], (*order()[1:], order()[1]), (*order(), "task_state")]:
        page._action("reorder:" + "|".join(invalid))
        assert page.draft == before
    page._action("toggle:task_state")
    assert page.draft == before
    page._action("move:tool_excerpt:1")
    assert order() == (others[0], "tool_excerpt", *others[1:])
    for pos in (len(others), 2, 0):
        expected = (*others[:pos], "tool_excerpt", *others[pos:])
        page._action("reorder:" + "|".join(expected))
        assert order() == expected
        assert page._message == ""
    # 使用日志样例，先提取再限长，避免动态限额先消费同一条消息。
    page._sample_choice = "tier:tool_excerpt"
    preview = page._project_sample(registry.describe("ingest", page.draft))
    assert tuple(m["id"] for m in preview["metrics"]) == order()
    assert preview["metrics"][order().index("tool_excerpt")]["changed"] == 1

    monkeypatch.setattr(PluginConfigStore, "_path", lambda self, name: tmp_path / name / "config.json")
    page._action("apply")
    assert tuple(t.id for t in registry.resolve_chain("ingest")) == order()
    assert PipelineLayout.load() == page.draft


def test_explicit_order_overrides_plugin_phases_and_preserves_guards(registry, monkeypatch):
    from unittest.mock import MagicMock

    from plugins.qt_frontend.widgets.cards.settings.context_pipeline_page import ContextPipelinePage

    add_compression(registry, monkeypatch)
    page = ContextPipelinePage.__new__(ContextPipelinePage)
    page.__dict__.update(
        registry=registry,
        stage="send",
        draft=registry.layout,
        _update_js=lambda: None,
        _reorder_refresh_timer=MagicMock(),
        _llm_config=lambda: {"context_limit": 8192},
        selected_tier="task_state",
    )
    requested = ["task_state", "tool_repeat", "codex_compact", "codex_normalize", "sensitive_text"]
    page._action("reorder:" + "|".join(requested))
    plan = registry.describe("send", page.draft)
    assert [tier.id for tier in plan.chain] == requested
    assert [tier.id for tier in registry.describe("ui", page.draft).chain] == requested
    preview = page._project_sample(plan)
    assert "拖到历史压缩之后" in preview["metrics"][0]["note"]
    page._action("move:sensitive_text:-1")
    assert [t.id for t in registry.describe("send", page.draft).chain][-2:] == ["sensitive_text", "codex_normalize"]

    registry._layout = page.draft
    messages = registry.tiers()["task_state"].preview_sample("send")["messages"]
    messages[0]["content"] += "\napi_key=demo_sensitive_token"
    view = ContextPipeline(registry).project_for_send(messages, {"context_limit": 8192})
    assert view.compaction_cache["active"] and view.summary_request
    assert "demo_sensitive_token" not in str((view.messages, view.compaction_cache, view.summary_request))


def test_repeat_before_compression_does_not_reference_an_earlier_group(registry, monkeypatch):
    add_compression(registry, monkeypatch)
    registry._layout = PipelineLayout(order=("tool_repeat", "codex_compact", "codex_normalize"))
    sample = registry.tiers()["tool_repeat"].preview_sample("send")["messages"]
    calls = sample[0]["tool_calls"]
    messages = [
        {**sample[0], "tool_calls": calls[:1]},
        sample[1],
        {"role": "user", "content": "继续"},
        {**sample[0], "tool_calls": calls[1:2]},
        sample[2],
    ]
    assert ContextPipeline(registry).project_for_send(messages, {"context_limit": 8192}).messages == messages


def test_custom_plugin_phase_only_sets_initial_position():
    from types import SimpleNamespace

    from plugins.context_pipeline.registries.context_policy_registry import ordered_tiers

    tiers = [SimpleNamespace(id=key, order=10, pipeline_phase=phase) for key, phase in (("a", 1), ("b", -1), ("c", 0))]
    assert [tier.id for tier in ordered_tiers(tiers, ())] == ["b", "c", "a"]
    assert [tier.id for tier in ordered_tiers(tiers, ("a", "c", "b"))] == ["a", "c", "b"]


def test_editor_uses_resolver_dependencies_and_only_groups_changed_thresholds(registry, monkeypatch):
    from plugins.qt_frontend.dependencies import context_editor

    add_compression(registry, monkeypatch)
    layout = PipelineLayout(excluded=("codex_compact",))
    plan = context_editor.describe("send", layout)
    assert any("codex_compact" in missing for missing in plan.missing_tiers.values())
    assert context_editor.threshold_changes(
        {"a::first": 1, "b::second": 2, "a::third": 3, "bad": 4}, {"a::first": 1}
    ) == {"b": {"second": "2"}, "a": {"third": "3"}}
