"""预览的内存限制不能改变原始参数、显示内容或插件热更新行为。"""

import orjson
import pytest

from plugins.conversation_engine import dependencies
from plugins.conversation_engine.core.conversation import message_content as messages


@pytest.mark.parametrize("text", ["a", "汉", "🦊", '🦊汉"\\\n'])
@pytest.mark.parametrize("length", [49995, 49996, 49997, 210000])
def test_preview_matches_full_decode(text, length):
    value = [text * length]
    full = orjson.dumps(value).decode()
    assert messages._tool_argument_json(value) == messages._safe_truncate_json_array_or_object(full)


def test_modes_survive_unknown_names_and_reload(monkeypatch):
    class Registry:
        version = 1

        def get_render_mode(self, name):
            return "inline" if self.version == 1 else "expand"

    registry = Registry()
    monkeypatch.setattr(dependencies, "tools_registry", lambda: registry)
    monkeypatch.setattr(messages, "_render_mode_memo", (None, {}))
    for i in range(messages._RENDER_MODE_LIMIT * 3):
        assert messages._lookup_render_mode(str(i)) == "inline"
    assert len(messages._render_mode_memo[1]) <= messages._RENDER_MODE_LIMIT
    registry.version += 1
    assert messages._lookup_render_mode("0") == "expand"
    assert messages._lookup_render_mode("x" * 10000) == "expand"
    assert set(messages._render_mode_memo[1]) == {"0"}


def test_render_mode_follows_live_registry_without_retaining_it(monkeypatch):
    import gc
    import weakref

    from plugins.tool_runtime.toolkit.registry import ToolRegistry

    registry = ToolRegistry()
    ref = weakref.ref(registry)
    monkeypatch.setattr(messages, "_render_mode_memo", (None, {}))
    monkeypatch.setattr(dependencies, "tools_registry", ref)
    block = {"type": "tool_result", "name": "sample", "result": "正文", "tool_call_id": "id"}
    assert "正文" in messages.content_to_markdown([block])
    assert registry.register("sample", schema={}, render_mode="inline", source="plugin:test", danger="safe")
    assert "正文" not in messages.content_to_markdown([block])
    assert registry.unregister("sample")
    assert "正文" in messages.content_to_markdown([block])
    del registry
    gc.collect()
    assert ref() is None
