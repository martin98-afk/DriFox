# -*- coding: utf-8 -*-
"""WebView 内嵌图标必须内联为 data URI（不能引用 qrc:）。

## 为什么要这组测试

Servo 宿主没有 qrc scheme 的取图通路：实测 `<img src="qrc:/icons/x.svg">` 的
`complete=true` 但 `naturalWidth/naturalHeight` 恒为 0，页面只剩破图占位
（用户报「webview 上部分 icon 渲染失败」，走插件目录 data URI 的图标正常，
回退主程序 qrc 的图标全破）。QtWebEngine 侧同样按 CORS 白名单拦截 qrc:。

因此凡是拼进 WebView HTML 的图标都必须 base64 内联；这里锁住工具图标与
子智能体卡片图标两条链的输出形态。
"""

import base64
import importlib.util
from pathlib import Path

import plugins.qt_frontend.widgets.render_helpers as rh

_PLUGIN = Path(__file__).resolve().parents[2] / "plugins" / "system-subagent"

# 真实存在于 icons.qrc / icons_light.qrc 的文件名
_ICON = "设置-subagent"


def _load_session_card():
    spec = importlib.util.spec_from_file_location("subagent_session_card", _PLUGIN / "ui" / "session_card.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _assert_inline_svg(html: str, size: int) -> None:
    assert html.startswith('<img src="data:image/svg+xml;base64,')
    assert "qrc:" not in html, "HTML 内不得出现 qrc: 路径（Servo/QtWebEngine 取不到图）"
    assert f"width:{size}px;height:{size}px" in html
    svg = base64.b64decode(html.split("base64,")[1].split('"')[0])
    assert svg.lstrip().startswith(b"<svg")


def test_qrc_icon_data_uri_reads_real_resource(qapp):
    uri = rh.qrc_icon_data_uri(_ICON)
    assert uri.startswith("data:image/svg+xml;base64,")
    assert base64.b64decode(uri.split("base64,")[1]).lstrip().startswith(b"<svg")


def test_qrc_icon_data_uri_missing_icon_is_empty(qapp):
    assert rh.qrc_icon_data_uri("__绝对不存在的图标__") == ""


def test_tool_icon_html_is_inlined(qapp):
    html = rh._get_tool_icon_html(_ICON, 18, tool_name=None)
    _assert_inline_svg(html, 18)


def test_tool_icon_html_fallback_is_inlined(qapp):
    # 图标名不存在时回退 DEFAULT_FALLBACK_ICON，产物同样必须是内联 data URI
    html = rh._get_tool_icon_html("__不存在__", 18, tool_name=None)
    _assert_inline_svg(html, 18)


def test_subagent_card_icon_html_is_inlined(qapp):
    module = _load_session_card()
    _assert_inline_svg(module._get_subagent_icon_html(_ICON, 16), 16)
