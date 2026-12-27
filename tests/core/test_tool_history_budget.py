"""大窗口长任务的周期摘要。覆盖发送、实时预览、恢复和异常边界。"""

from copy import deepcopy

import pytest

from plugins.conversation_engine.core.context.pipeline import ContextPipeline
from plugins.conversation_engine.core.context.request import RequestContext
from tests.core.test_codex_context import SYSTEM, group, settings as settings, user, wire

CONFIG = {"context_limit": 1_000_000, "模型名称": "gpt-4"}


def _history(count=14):
    raw = [SYSTEM, user("固定规则", _hook_event="SessionStart"), user("目标：定位日志中的错误，不要重复写入")]
    for index in range(count):
        raw.extend(group(index * 2, 500, parallel=2))
    return raw


def test_large_window_waits_for_configured_threshold_unless_tools_opt_in(settings):
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "plugins/system-context/.drifox-plugin/plugin.json"
    fields = json.loads(path.read_text(encoding="utf-8"))["config_schema"]["fields"]
    defaults = {field["key"]: field.get("default") for field in fields}
    settings.update(codex_effective_percent="100", codex_auto_compact_limit="82", codex_compact_unit="percent")
    raw = _history(80)
    pipeline = ContextPipeline()
    view = pipeline.project_for_send(raw[1:], CONFIG, reported_tokens=77_653)
    assert 65536 < view.used_tokens < view.target_tokens == 820_000
    assert not view.summary_request and not view.compaction_cache
    assert int(defaults["codex_tool_history_tokens"]) == 0
    # 追加下一轮，使上一轮成为可摘要的完整历史。
    history = [*raw[1:], user("继续")]
    assert not pipeline.project_for_send(history, CONFIG, reported_tokens=819_999).summary_request
    reached = pipeline.project_for_send(history, CONFIG, reported_tokens=820_000)
    assert reached.summary_request and reached.compaction_cache["state"]["trigger"] == "window"

    settings["codex_tool_history_tokens"] = "65536"
    ctx = RequestContext()
    first = ctx.project(raw, CONFIG, [], lambda _: "保留这份摘要")
    assert ctx.cache["state"]["trigger"] == "tool_history"
    settings.pop("codex_tool_history_tokens")
    # 关闭提前摘要后，旧摘要仍可复用。后续工具累计超过旧阈值也不重新摘要。
    restored = RequestContext(deepcopy(ctx.cache))
    for index in range(80):
        raw.extend(group(200 + index, 1000))
    second = restored.project(raw, CONFIG, [], lambda _: pytest.fail("不应再次触发工具历史摘要"))
    assert second[: len(first)] == first


@pytest.mark.parametrize("responses", [False, True])
def test_loop_checkpoint_is_stable_and_keeps_complete_groups(settings, responses):
    settings.update(codex_tool_history_tokens="9000", codex_recent_tokens=3600)
    raw = _history()
    before = deepcopy(raw)
    requests = []

    def summarize(request):
        requests.append(request)
        return "首批日志已核对，勿重复写入"

    ctx = RequestContext()
    first = ctx.project(raw, CONFIG, [], summarize)
    assert raw == before and len(requests) == 1
    assert raw[1] in first and raw[2] in first and first[-9:] == raw[-9:]
    assert len(first) < len(raw)
    assert first.index(raw[2]) > next(i for i, msg in enumerate(first) if msg.get("_compaction_summary"))
    assert [m["tool_call_id"] for m in first if m["role"] == "tool"] == [
        call["id"] for m in first for call in m.get("tool_calls", [])
    ]
    preview = ContextPipeline().project_for_ui(raw[1:], CONFIG, cache=ctx.cache, replay_only=True)
    assert first[1:] == preview.messages and not preview.summary_request
    restored = RequestContext(deepcopy(ctx.cache))
    raw.extend(group(50, 100))
    second = restored.project(raw, CONFIG, [], summarize)
    previous = wire(first, responses)[1]
    assert wire(second, responses)[1][: len(previous)] == previous
    assert len(requests) == 1
    for index in range(51, 76):
        raw.extend(group(index, 600))
        latest = restored.project(raw, CONFIG, [], summarize)
        assert raw[2] in latest and latest[-2:] == raw[-2:]
    assert 1 < len(requests) < 6
    assert "首批日志已核对" in str(requests[-1].messages)


def test_trigger_only_counts_tool_groups_of_latest_task(settings):
    settings.update(codex_tool_history_tokens=6000, codex_recent_tokens=0)
    pipeline = ContextPipeline()
    history = _history()[1:]
    assert pipeline.project_for_send(history, CONFIG).summary_request
    assert not pipeline.project_for_ui(history, CONFIG, replay_only=True).compaction_cache
    assert not pipeline.project_for_send([*history, user("另一个请求"), *group(91, 500)], CONFIG).summary_request
    assert not pipeline.project_for_send([user("内容" * 8000), *group(0, 100)], CONFIG).summary_request
    assert not pipeline.project_for_send([user("搜"), *group(0, 8000, parallel=4)], CONFIG).summary_request
    assert not pipeline.project_for_send(history[:-1], CONFIG).summary_request
    settings["codex_tool_history_tokens"] = "0"
    assert pipeline.project_for_send(history, CONFIG).messages == history
    assert pipeline.project_for_send(history, {"context_limit": 8192}).summary_request


def test_checkpoint_after_failure_and_edits(settings):
    settings.update(codex_tool_history_tokens=8000, codex_recent_tokens=0)
    raw = _history()
    ctx = RequestContext()
    first = ctx.project(raw, CONFIG, [], lambda request: "")
    assert "历史摘录" in str(first) and first[-9:] == raw[-9:]
    raw[4] = {**raw[4], "content": "校正后数据"}
    second = ctx.project(raw, CONFIG, [], lambda request: "校正后摘要")
    assert "校正后摘要" in str(second) and "历史摘录" not in str(second)
    assert "校正后数据" in raw[4]["content"]


def test_tool_checkpoint_keeps_trailing_hook_and_skips_empty_summary(settings):
    settings.update(codex_tool_history_tokens=6000, codex_recent_tokens=0)
    history = [*_history()[1:], user("校验失败，请检查输出", _hook_event="PostToolUse")]
    pipeline = ContextPipeline()
    projected = pipeline.project_for_send(history, CONFIG)
    assert projected.summary_request and projected.messages[-10:] == history[-10:]
    settings["codex_summary_tokens"] = 1
    assert pipeline.project_for_send(history, CONFIG).messages == history


def test_local_only_checkpoint_never_requests_model(settings):
    settings.update(codex_tool_history_tokens=6000, codex_recent_tokens=0, codex_model_summary=False)
    history = _history()[1:]
    projected = ContextPipeline().project_for_send(history, CONFIG)
    assert "历史摘录" in str(projected.messages)
    assert projected.messages[-9:] == history[-9:] and not projected.summary_request
