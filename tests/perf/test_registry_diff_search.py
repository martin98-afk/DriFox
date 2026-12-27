"""注册表读取和发布、差异预览、长会话检索的本地基准。仅校验结果，不设耗时阈值。"""

import random
from statistics import median
from time import perf_counter_ns

import pytest

pytestmark = pytest.mark.perf


def _measure(label, fn, repeat=1):
    result = expected = fn()
    samples = []
    for _ in range(13):
        start = perf_counter_ns()
        for _ in range(repeat):
            result = fn()
        samples.append((perf_counter_ns() - start) / repeat / 1e6)
        assert result == expected
    print(f"{label} median_ms={median(samples):.4f}")


def test_plugin_registration_reads():
    from drifox_zero import turns
    from plugins.tool_runtime.toolkit.registry import ToolRegistry

    registry = ToolRegistry()
    names = [f"entry_{i}" for i in range(2000)]
    random.Random(12).shuffle(names)
    with registry.notify_batch():
        for name in names:
            assert registry.register(name, {}, source="plugin:bench", danger="safe")

    def lookup():
        for name in names:
            assert registry.get(name) is not None
            assert registry.has(name)

    _measure("listed names", registry.names, 25)
    _measure("get + has, 2000 tools", lookup)
    turns.Version().run(_measure, "session get + has, 2000 tools", lookup)
    entries = registry.snapshot()

    def publish():
        registry.replace_plugin_tools("bench", entries, entries, None)

    _measure("publish 2000 tools", publish)
    assert registry.names() == sorted(names)


def test_diff_changes(qapp):
    from plugins.qt_frontend.utils import diff_highlight as dh
    from plugins.qt_frontend.widgets.render_helpers import _render_diff_preview

    changes = ["--- a/source.py", "+++ b/source.py", "@@ -1,240 +1,240 @@"]
    for i in range(240):
        changes.extend((f"-    data_{i} = calculate(old_{i})", f"+    data_{i} = calculate(new_{i})"))
    diff = "\n".join(changes)

    def render():
        return _render_diff_preview(diff)

    def cold():
        dh._highlight_code_line_cached.cache_clear()
        return render()

    try:
        assert cold().count('class="word-add"') == 480
        _measure("240 replacements cold", cold)
        _measure("240 replacements warm", render)
        old = "token " * 120 + "old"
        new = "token " * 120 + "new"
        _measure("repeated tokens", lambda: dh._highlighted_word_diff_html(old, new, None))
        _measure("appended words", lambda: dh._highlighted_word_diff_html(old, old + " + 1", None))
    finally:
        dh._highlight_code_line_cached.cache_clear()


def test_session_lookup():
    from plugins.session_storage.store.session_search import make_hit

    log = "事件 编号 1024，build successful. " * 12000
    for label, content in (("early", "Straße" + log), ("late", log + "Straße"), ("miss", log)):
        msg = {"content": content, "role": "tool"}

        def find():
            return make_hit("test", 0, None, msg, "strasse")

        hit = find()
        assert (hit["match_offset"] if hit else -1) == content.casefold().find("strasse")
        _measure(f"search long message {label}", find)


def test_request_steering():
    from plugins.conversation_engine.core.context.request import _restore_steering, _split_steering

    history = [
        {"role": "assistant", "tool_calls": [{"id": str(i)}]} if i % 2 else {"role": "tool", "content": str(i)}
        for i in range(12000)
    ]
    projected = history[2000:]
    note = {"role": "user", "content": "继续", "_turn_steering": True}
    for label, raw in (
        ("none", history),
        ("tail", [*history, note, note]),
        ("mixed", [*history[:-3], note, *history[-3:], note]),
    ):

        def run():
            stable, notes = _split_steering(raw)
            return _restore_steering(projected, stable, notes) if notes else projected

        assert run() == raw[2000:]
        _measure(f"12000 messages, steering {label}", run)
