"""离线回放插件钩子、工具参数流和子智能体状态卡。只比较同机中位数。"""

from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace
from typing import Any

import pytest

pytestmark = pytest.mark.perf


def _measure(label, run):
    expected = run()
    samples = []
    for _ in range(9):
        start = perf_counter_ns()
        result = run()
        samples.append((perf_counter_ns() - start) / 1e6)
        assert result == expected
    print(f"{label} p50_ms={median(samples):.3f}")
    return expected


def test_plugin_tool_matchers(monkeypatch):
    from plugins.conversation_engine.core.hooks.hook_manager import HookManager, HookMatchRule
    from plugins.tool_runtime import toolkit
    from plugins.tool_runtime.toolkit.registry import ToolRegistry
    from plugins.tool_runtime.toolkit.tool_name_mapper import ToolNameMapper

    monkeypatch.setattr(toolkit, "_ensure_plugin_tools_loaded", lambda: None)
    monkeypatch.setattr(ToolRegistry, "_instance", ToolRegistry())
    monkeypatch.setattr(ToolNameMapper, "_alias_snapshot", None)
    manager = HookManager.__new__(HookManager)
    manager._disabled_component_keys = lambda: frozenset()
    manager._hooks = {
        "PreToolUse": [HookMatchRule(matcher=f"tool:alias_{i}") for i in range(128)],
        "PostAssistantMessage": [HookMatchRule(matcher=f"^rule{i}") for i in range(128)],
    }
    text = "模型输出" * 25000
    for event in manager._hooks:
        ctx = {"tool_name": "read", "response": text if event == "PostAssistantMessage" else ""}
        assert _measure(event, lambda: manager.trigger_event(event, ctx, trigger_async=False)) == []


def test_subagent_args():
    from plugins.conversation_engine.core.workers.subagent_worker import SubAgentExecutor

    worker = SubAgentExecutor("perf", "explore", "inspect", {}, agent_manager=None)
    piece = "结果内容🦊abc"
    begin = SimpleNamespace(type="tool_call_begin", tool_call_id="a", name="write", index=0)
    delta = SimpleNamespace(type="tool_args_delta", tool_call_id="", index=0, text=piece)
    events = [begin] + [delta] * 12000
    _, calls, _ = _measure("subagent 12k chunks", lambda: worker._aggregate_events(events))
    assert calls[0]["function"]["arguments"] == piece * 12000


def test_task_status(qapp, qtbot):
    from PyQt5 import sip

    from plugins.qt_frontend.widgets.cards.floating.sub_agent_compact_widget import SubAgentCompactFloatingWidget
    from plugins.qt_frontend.widgets.render_helpers import _ensure_qrc_registered

    _ensure_qrc_registered()
    card = SubAgentCompactFloatingWidget()
    qtbot.addWidget(card)
    for i in range(12):
        card.add_task(str(i), "检查", "核对项目文件")
    card._stop_rotation()
    assert card._task_rows["0"]._rotating_icon._renderer.isValid()

    def rotate():
        for _ in range(45):
            card._update_all_rotations()
        return card._rotation_angle

    _measure("12 rows x 45 frames", rotate)

    def history():
        other = SubAgentCompactFloatingWidget()
        try:
            for i in range(8):
                other.show_completed_task(str(i), "检查", "核对项目文件", tool_call_count=1000)
            return [row.tool_count_label.text() for row in other._task_rows.values()]
        finally:
            sip.delete(other)

    assert _measure("8 completed tasks x 1000 calls", history) == ["🔧1000"] * 8


def test_chat_stream():
    from importlib import import_module

    from openai.types.chat.chat_completion_chunk import ChoiceDelta

    transport = import_module("plugins.system-transports.transports.openai_chat").OpenAIChatTransport()
    samples: tuple[dict[str, Any], ...] = ({"content": "正文"}, {"reasoning": "思考"})
    for data in samples:
        delta = ChoiceDelta(**data)
        chunk = SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)], usage=None)
        chunks = [chunk] * 8000

        def stream():
            return "".join(event.text for event in transport.to_events(chunks))

        assert _measure(f"8k {next(iter(data))}", stream) == next(iter(data.values())) * 8000
