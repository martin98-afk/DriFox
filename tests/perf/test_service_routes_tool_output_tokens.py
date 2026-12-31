"""固定服务查询、工具卡片和长对话输入。只断言结果，计时用于同机比较。"""

from statistics import median
from time import perf_counter_ns

import pytest

pytestmark = pytest.mark.perf


def _measure(label, run):
    expected = run()
    times = []
    for _ in range(13):
        start = perf_counter_ns()
        actual = run()
        times.append((perf_counter_ns() - start) / 1e6)
        assert actual == expected
    print(f"{label} median_ms={median(times):.3f}")
    return expected


def test_runtime_routes(monkeypatch):
    from drifox_zero import application
    from drifox_zero.capabilities.registry import CapabilityRegistry
    from drifox_zero.distribution import bundled, runtime_contracts

    reg = CapabilityRegistry()
    monkeypatch.setattr(CapabilityRegistry, "_instance", reg)
    try:
        contract = application._Contract("frontend.active_view", "extension_host")
        assert contract
        manifest = bundled()["extension_host"]
        assert _measure("optional x1000", lambda: sum(bool(contract) for _ in range(1000))) == 1000
        assert _measure("resolve x500", lambda: [reg.resolve_declared("extension_host") for _ in range(500)])
        assert _measure("uses x500", lambda: [runtime_contracts("extension_host", manifest) for _ in range(500)])
    finally:
        reg.clear()


def test_tool_output(qapp, monkeypatch):
    from plugins.qt_frontend import dependencies
    from plugins.qt_frontend.widgets import render_helpers as renderer
    from plugins.tool_backend.toolkit.registry import ToolRegistry

    registry = ToolRegistry()
    monkeypatch.setattr(dependencies, "tools_registry", lambda: registry)
    for name in ("inline", "none", "default"):
        schema = {"function": {"name": name, "parameters": {"type": "object"}}}
        assert registry.register(name, schema, source="plugin:demo", danger="safe", render_mode=name)
    args = {"path": "src/工作目录/demo.py"}
    for mode in ("inline", "none"):
        result = _measure(
            f"{mode} x200", lambda: [renderer.render_tool_block(mode, args, "ok", True) for _ in range(200)]
        )
        assert bool(result[0]) == (mode == "inline")
    text = "处理中 <log> 数据 1234567890\\n" * 80000

    def render():
        return renderer.render_tool_block("default", args, text, True, tool_call_id="call-1", body_only=True)

    body = _measure("expand long result", render)
    assert f"共 {len(text) - 80000} 字符" in body
    assert "data-copy=" in body


def test_token_replay():
    from plugins.foundation.infra import token_estimator as te

    items = [{"role": "user", "content": f"请分析 {i} 处代码"} for i in range(4000)]
    extra = [{"role": "assistant", "content": f"结果 {i}"} for i in range(60)]
    expected = sum(te.per_message_tokens(m) for m in items + extra)

    def append():
        te.clear_session_token_caches(keep_text_estimates=True)
        history = items.copy()
        result = te.count_messages_tokens(history)
        for msg in extra:
            history.append(msg)
            result = te.count_messages_tokens(history)
        return result

    try:
        assert _measure("4000 messages + 60 replies", append) == expected
        last = {"role": "assistant", "content": [{"type": "text", "text": str(i)} for i in range(2000)]}
        assert _measure("2000 parts", lambda: te.count_messages_tokens([last])) == te.per_message_tokens(last)
    finally:
        te.clear_session_token_caches()
