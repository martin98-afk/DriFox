"""工具输出的显示、截断、复制和插件输入保持一致。"""

import base64
import hashlib
from html import escape

import orjson
import pytest

from plugins.qt_frontend.widgets import render_helpers as renderer
from plugins.tool_backend import toolkit
from plugins.tool_backend.toolkit.registry import ToolRegistry


@pytest.fixture
def registry(monkeypatch, qapp):
    tools = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", tools)
    monkeypatch.setattr(toolkit, "_ensure_plugin_tools_loaded", lambda: None)
    return tools


@pytest.mark.parametrize(
    "text",
    [
        "\\n" * 5000 + "不可见",
        "\\n" * 4999 + "🦊",
        "\\n" * 4998 + "<&\\n",
        "x" * 4999 + "\\n\\",
        "前缀" + r"\\n" * 4000,
        "输出 <tag> ' \" &\n" * 800,
    ],
)
def test_copy_matches_the_visible_text(registry, text):
    full = text.replace("\\n", "\n")
    prefix = full[:5000]
    html = renderer._render_text_output(text, "plain")
    if not prefix.strip():
        assert html == ""
        return
    assert f">{escape(prefix)}</pre>" in html
    assert f'data-copy="{base64.b64encode(prefix.encode()).decode()}"' in html
    assert ("已截断显示" in html) == (len(full) > 5000)
    if len(full) > 5000:
        assert f"共 {len(full)} 字符" in html


def test_plugin_receives_original_result_even_if_preview_is_short(registry):
    seen = []

    def custom(output, name, args, success):
        seen.append(output.content)
        return "<div>专属结果</div>"

    schema = {"function": {"name": "custom", "parameters": {"type": "object"}}}
    assert registry.register("custom", schema, source="plugin:demo", danger="safe", render=custom)
    raw = "<消息>\\n" * 20000
    assert renderer._render_text_output(raw, "custom") == "<div>专属结果</div>"
    assert seen == [raw]


def test_long_result_retains_original_block_identity(registry):
    args = {"z": "路径|🦊", "a": [1, 2]}
    raw = ("x" * 65535 + "🦊\\n|标签") * 3
    data = orjson.dumps(args, option=orjson.OPT_SORT_KEYS).decode()
    key = hashlib.sha1(f"plain|{data}|{raw}|True".encode()).hexdigest()[:12]
    html = renderer.render_tool_block("plain", args, raw, True, tool_call_id="k", collapsed=True)
    assert f'data-block-key="tool-{key}"' in html and 'data-lazy-body="1"' in html
