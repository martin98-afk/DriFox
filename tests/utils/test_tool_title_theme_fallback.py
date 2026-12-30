# -*- coding: utf-8 -*-
"""工具标题三色按主题深浅回退：浅色主题下橙/青换深色版，深色主题下紫换亮紫版。

背景：TOOL_TITLE #FFA500 / TOOL_TITLE_MCP #00BCD4 在浅色主题底上对比度仅 1.5~2.0，
TOOL_TITLE_SUBAGENT #9C27B0 在深色主题底上仅 2.2~3.3。系统主题 YAML 均未声明
tool_title 键，全部落在类默认值上。
"""

from pathlib import Path

import pytest

from plugins.qt_frontend.utils import design_tokens
from plugins.qt_frontend.utils.theme_manager import theme_manager


class _FreshColors(design_tokens.Colors):
    _cached_theme_items = None


@pytest.fixture
def patch_refresh(monkeypatch):
    def _run(theme, light):
        monkeypatch.setattr(design_tokens, "current_theme", lambda: theme)
        monkeypatch.setattr(design_tokens, "_apply_tooltip_style", lambda: None)
        monkeypatch.setattr(theme_manager, "is_light_theme", lambda *a, **k: light)
        _FreshColors.refresh()

    return _run


def test_light_theme_uses_dark_orange_and_cyan(patch_refresh):
    patch_refresh({"text_primary": "#0f172a", "accent": "#2563eb"}, light=True)
    assert _FreshColors.TOOL_TITLE == "#9A3412"
    assert _FreshColors.TOOL_TITLE_MCP == "#155E75"
    # 紫色在浅底本来就足够（4.6~5.5:1），保持默认
    assert _FreshColors.TOOL_TITLE_SUBAGENT == "#9C27B0"


def test_dark_theme_keeps_orange_cyan_and_brightens_purple(patch_refresh):
    patch_refresh({"text_primary": "#f7f4ef", "accent": "#7fc7ff"}, light=False)
    assert _FreshColors.TOOL_TITLE == "#FFA500"
    assert _FreshColors.TOOL_TITLE_MCP == "#00BCD4"
    assert _FreshColors.TOOL_TITLE_SUBAGENT == "#C084FC"


def test_explicit_theme_keys_win_over_fallback(patch_refresh):
    patch_refresh(
        {
            "text_primary": "#0f172a",
            "tool_title": "#123456",
            "tool_title_mcp": "#234567",
            "tool_title_subagent": "#345678",
        },
        light=True,
    )
    assert _FreshColors.TOOL_TITLE == "#123456"
    assert _FreshColors.TOOL_TITLE_MCP == "#234567"
    assert _FreshColors.TOOL_TITLE_SUBAGENT == "#345678"


def test_switch_light_to_dark_restores_defaults(patch_refresh):
    """浅→深切换后不得残留浅色主题的深橙/深青。"""
    patch_refresh({"text_primary": "#0f172a"}, light=True)
    patch_refresh({"text_primary": "#f7f4ef"}, light=False)
    assert _FreshColors.TOOL_TITLE == "#FFA500"
    assert _FreshColors.TOOL_TITLE_MCP == "#00BCD4"


def test_all_system_themes_meet_contrast_floor(monkeypatch):
    """系统主题逐个过一遍：浅色主题橙/青、深色主题紫都不低于 4.5:1。"""
    # 只读取随包主题，避免先前测试的临时插件目录和用户同名主题污染样本。
    roots = [Path(__file__).resolve().parents[2] / "plugins/system-themes/themes"]
    catalog = theme_manager._read_catalog(roots, force=True)
    monkeypatch.setattr(theme_manager, "_themes", catalog.themes)
    monkeypatch.setattr(theme_manager, "_themes_loaded", True)

    def _lum(hex_color):
        h = hex_color.lstrip("#")
        vals = []
        for i in (0, 2, 4):
            c = int(h[i : i + 2], 16) / 255
            vals.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
        return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]

    def _contrast(a, b):
        hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
        return (hi + 0.05) / (lo + 0.05)

    # 先采集明暗判定再 patch，避免被替换后的 is_light_theme 污染后续主题
    items = []
    for tid in theme_manager.list_themes():
        theme = theme_manager.get_theme(tid) or {}
        colors = theme.get("colors") or {}
        bg = colors.get("content_bg") or colors.get("card_bg_solid")
        if isinstance(bg, str) and bg.startswith("#"):
            items.append((tid, colors, bg, bool(theme_manager.is_light_theme(tid))))

    checked = 0
    for tid, colors, bg, light in items:
        _FreshColors._cached_theme_items = None
        monkeypatch.setattr(design_tokens, "current_theme", lambda c=colors: c)
        monkeypatch.setattr(design_tokens, "_apply_tooltip_style", lambda: None)
        monkeypatch.setattr(theme_manager, "is_light_theme", lambda *a, **k: light)
        _FreshColors.refresh()
        for attr in ("TOOL_TITLE", "TOOL_TITLE_MCP", "TOOL_TITLE_SUBAGENT"):
            color = getattr(_FreshColors, attr)
            ratio = _contrast(color, bg)
            assert ratio >= 4.5, f"{tid} {attr} {color} on {bg} = {ratio:.2f}"
        checked += 1
    assert checked >= 10

def test_resolve_tool_title_colors_honors_theme_override():
    out = design_tokens.resolve_tool_title_colors(
        {"tool_title": "#010203", "tool_title_mcp": "#040506"}, is_light=True
    )
    assert out["tool_title"] == "#010203"
    assert out["tool_title_mcp"] == "#040506"
    assert out["tool_title_subagent"] == "#9C27B0"

def test_build_css_var_js_emits_tool_title_vars():
    """主题刷新注入的 JS 必须带上工具标题三色，否则已渲染卡片切主题不跟随。"""
    from plugins.qt_frontend.utils.theme_refresh import _build_css_var_js

    light_js = _build_css_var_js({"accent": "#2563eb"}, True)
    assert "setProperty('--dfx-tool-title','#9A3412')" in light_js
    assert "setProperty('--dfx-tool-title-mcp','#155E75')" in light_js
    assert "setProperty('--dfx-tool-title-subagent','#9C27B0')" in light_js

    dark_js = _build_css_var_js({"accent": "#2563eb"}, False)
    assert "setProperty('--dfx-tool-title','#FFA500')" in dark_js
    assert "setProperty('--dfx-tool-title-mcp','#00BCD4')" in dark_js
    assert "setProperty('--dfx-tool-title-subagent','#C084FC')" in dark_js
