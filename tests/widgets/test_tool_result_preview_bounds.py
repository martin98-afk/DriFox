"""工具折叠标识、展开内容和插件回调与完整文本处理保持一致。"""

import base64
import hashlib
from html import escape

import orjson
import pytest

from plugins.qt_frontend.widgets import render_helpers as renderer
from plugins.tool_backend import toolkit
from plugins.tool_backend.toolkit.registry import ToolRegistry


@pytest.fixture
def registry(qapp, monkeypatch):
    reg = ToolRegistry()
    monkeypatch.setattr(ToolRegistry, "_instance", reg)
    monkeypatch.setattr(toolkit, "_ensure_plugin_tools_loaded", lambda: None)
    monkeypatch.setattr(renderer, "_ICON_HTML_CACHE", {})
    monkeypatch.setattr(renderer, "_ICON_HTML_CACHE_VER", -1)
    return reg


@pytest.mark.parametrize(
    "text",
    [
        "x" * 4999 + "\\n",
        "x" * 4999 + "\\n后",
        "<>&🦊" + "\\n" * 4996 + "多余",
        "中文 | <b>\\n🦊\n" * 16000,
    ],
    ids=["exact", "overflow", "escaped", "multiple-chunks"],
)
def test_lazy_result_matches_full_text_and_copy_payload(registry, text):
    args = {"z": "a|b", "b": "测试"}
    encoded = orjson.dumps(args, option=orjson.OPT_SORT_KEYS).decode()
    key = hashlib.sha1(f"probe|{encoded}|{text}|True".encode()).hexdigest()[:12]

    def render(**options):
        return renderer.render_tool_block("probe", args, text, True, tool_call_id="call-1", **options)

    shell = render()
    assert shell == render(collapsed=True)
    assert f'data-block-key="tool-{key}"' in shell and "data-lazy-body" in shell
    assert "data-copy" not in shell
    body = render(body_only=True)
    full = text.replace("\\n", "\n")
    raw = full[:5000]
    assert f">{escape(raw)}</pre>" in body
    assert f'data-copy="{base64.b64encode(raw.encode()).decode()}"' in body
    assert ("已截断显示" in body) == (len(full) > 5000)
    if len(full) > 5000:
        assert f"共 {len(full)} 字符" in body


def test_lazy_custom_renderer_receives_full_result(registry):
    calls = []

    def callback(result, *args):
        calls.append(result.content)
        return "<div>专用正文</div>"

    registry.register("probe", {}, danger="safe", source="plugin:test", render=callback)
    text = "原文\\n" * 10000
    shell = renderer.render_tool_block("probe", {}, text, True, tool_call_id="test")
    assert "data-lazy-body" in shell and "专用正文" not in shell
    body = renderer.render_tool_block("probe", {}, text, True, tool_call_id="test", body_only=True)
    assert "专用正文" in body and calls == [text, text]
    assert renderer._render_text_output("\\n" * 5000 + "尾部", "probe") == ""
    assert len(calls) == 2


def test_first_lookup_loads_inline_registration_before_checking_mode(registry, monkeypatch):
    from plugins.tool_backend import toolkit
    from plugins.tool_backend.toolkit.tool_name_mapper import ToolNameMapper

    def ensure_loaded():
        if not registry.get("probe"):
            registry.register("probe", {}, danger="safe", source="plugin:test", render_mode="inline")

    monkeypatch.setattr(toolkit, "_ensure_plugin_tools_loaded", ensure_loaded)
    monkeypatch.setattr(ToolRegistry, "_instance", registry)
    monkeypatch.setattr(ToolNameMapper, "_alias_snapshot", None)
    first = renderer.render_tool_block("probe", {}, "ok", True)
    assert first and "cm-collapsible" not in first
    assert first == renderer.render_tool_block("probe", {}, "ok", True)
