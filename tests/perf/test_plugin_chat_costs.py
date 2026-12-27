"""插件声明解析、工具消息渲染和会话写入。显式运行，计时不设跨机阈值。"""

from itertools import count
from pathlib import Path
from statistics import median
from time import perf_counter

import pytest

pytestmark = pytest.mark.perf


def _measure(label, fn):
    result = fn()
    samples = []
    for _ in range(9):
        start = perf_counter()
        result = fn()
        samples.append((perf_counter() - start) * 1000)
    print(f"{label} p50_ms={median(samples):.3f}")
    return result


def test_resolve_plugin_declarations(monkeypatch):
    import json
    from types import SimpleNamespace

    from drifox_zero.capabilities.registry import CapabilityRegistry
    from plugins.extension_host.managers.plugin_manager import PluginManager

    root = Path(__file__).resolve().parents[2] / "plugins"
    plugins = {}
    for name in ("qt_frontend", "conversation_engine", "system-team", "system-providers"):
        path = root / name
        manifest = json.loads((path / ".drifox-plugin/plugin.json").read_bytes())
        plugins[name] = SimpleNamespace(path=path, manifest=manifest)
    manager = SimpleNamespace(get_plugin=plugins.get)
    monkeypatch.setattr(PluginManager, "get_instance", staticmethod(lambda: manager))
    registry = CapabilityRegistry()

    def resolve():
        for _ in range(250):
            for name in plugins:
                registry.resolve_declared(name)

    try:
        initial = [registry.resolve_declared(name) for name in plugins]
        assert all(initial)
        _measure("1000 declaration lookups", resolve)
        assert [registry.resolve_declared(name) for name in plugins] == initial
    finally:
        registry.clear()


def test_long_tool_reply(qapp):
    from plugins.qt_frontend.widgets import card_render_core as core

    output = "build succeeded, 0 errors, 0 warnings.\n" * 800
    blocks = [
        f'<tool>\nname: probe\nargs: {{"step":{i}}}\nresult: {output}success: true\ntool_call_id: call_{i}\n</tool>'
        for i in range(48)
    ]
    text = "\n".join(blocks)

    def render():
        return core._inject_tool_blocks(text, completed=False, compact=True, lazy_body=True)

    def expand():
        return core.find_tool_segment_by_call_id(text, "call_47")

    html = _measure("48 uncached tool shells", render)
    assert all(f'call_{i}"' in html for i in range(len(blocks)))
    assert _measure("find last tool", expand) == blocks[-1]
    assert _measure("sanitize tool reply", lambda: core._sanitize_incomplete_markdown(text)) == text

    mixed = "<tool>\nresult: " + "代码输出 test 日志\n" * 100000 + "\n</tool>"
    assert _measure("scan mixed prose for SVG", lambda: core._protect_inline_svg_blocks(mixed)) == mixed

    diff = "--- a/app.py\n+++ b/app.py\n" + "+line = 1\n-old = 2\n" * 1500
    edits = text.replace(output, f"done\ndiff:\n{diff}")
    shells = _measure(
        "48 edit diffs", lambda: core._inject_tool_blocks(edits, completed=False, compact=True, lazy_body=True)
    )
    assert shells.count("+1500") == shells.count("-1500") == 48

    args = '{\n  "data": "' + "示例文字 result: { }" * 3000 + '"\n}'
    body = f"name: probe\nargs: {args}\nresult: good\nsuccess: true\ntool_call_id: abc"
    assert "abc" in _measure("multiline args", lambda: core._render_tool_block_content.__wrapped__(body, compact=True))


def test_save_reasoning(tmp_path, monkeypatch):
    from plugins.session_storage.store.serde import deserialize, serialize
    from plugins.session_storage.store.session_store import SessionStore
    from plugins.session_storage.utils.db_manager import DatabaseManager

    monkeypatch.setattr(SessionStore, "_instance", None)
    monkeypatch.setattr(DatabaseManager, "_instance", None)
    monkeypatch.setattr(SessionStore, "_start_background_maintenance", lambda *args: None)
    store = SessionStore(str(tmp_path))
    messages = [
        {"role": "assistant", "content": f"结果 {i}", "reasoning_content": f"步骤 {i} " + "analysis 结果 " * 4096}
        for i in range(128)
    ]
    ids = count()

    def save():
        sid = f"reasoning-{next(ids)}"
        assert store.save_session({"session_id": sid, "messages": messages, "message_count": len(messages)})
        return sid

    try:
        blobs = _measure("encode 128 messages", lambda: [serialize(m) for m in messages])
        assert [deserialize(blob) for blob in blobs] == messages
        sid = _measure("save 128 messages", save)
        loaded = store.get_full_messages(sid)
        assert [m["reasoning_content"] for m in loaded] == [m["reasoning_content"] for m in messages]
    finally:
        store.close()


def test_large_message_decode():
    from random import Random

    from plugins.session_storage.store.serde import deserialize, serialize

    message = {"content": "测试" + Random(11).randbytes(1024 * 1024).hex()}
    blob = serialize(message)
    assert _measure("decode large message", lambda: deserialize(blob)) == message
