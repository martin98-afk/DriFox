# -*- coding: utf-8 -*-
"""启动期竞态：当前主题 id 未就绪时 get_current_colors 必须回退到完整 colors

回归：ui_theme_style 指向尚未加载（或因版本门禁永久不可用）的插件主题时，
get_current_theme() 返回空 dict，旧实现 get_current_colors() 静默返回 {}，
current_theme() 的下游按「字典必然完整」硬索引 card_bg_solid 即抛 KeyError
（card_viewers._load_skeleton / chart_viewer_card._inject_theme_vars）。
"""

from pathlib import Path

import pytest

from plugins.qt_frontend.utils.theme_manager import ThemeManager


@pytest.fixture
def theme_manager(monkeypatch):
    # 其他插件测试会换掉宿主目录。固定本用例的主题来源，不影响进程里已有的窗口。
    monkeypatch.setattr(ThemeManager, "_instance", None)
    manager = ThemeManager()
    system = Path(__file__).resolve().parents[2] / "plugins/system-themes/themes"
    monkeypatch.setattr(manager, "_theme_source_dirs", lambda: [system])
    return manager


# current_theme() 下游按完整字典硬索引的键（见 card_viewers._load_skeleton）
_REQUIRED = (
    "card_bg_solid",
    "content_bg",
    "border",
    "border_accent",
    "text_primary",
    "text_secondary",
    "text_muted",
    "accent",
    "accent_warm",
    "hover_bg",
    "selected_bg",
)


def test_current_colors_falls_back_when_theme_id_not_loaded(monkeypatch, theme_manager):
    """未就绪的 theme_id 不得返回空 colors，否则骨架首帧崩溃"""
    theme_manager._ensure_loaded()
    assert theme_manager.list_themes(), "内置主题应已加载，测试前置条件不成立"
    monkeypatch.setattr(
        theme_manager,
        "get_current_theme_id",
        lambda: "__theme_not_loaded_yet__",
    )
    colors = theme_manager.get_current_colors()
    assert colors, "未就绪主题 id 不得返回空 colors"
    for key in _REQUIRED:
        assert key in colors, f"回退 colors 缺 {key}"


def test_current_colors_returns_own_theme_when_available(monkeypatch, theme_manager):
    """正常路径不受影响：能取到主题时返回该主题自己的 colors"""
    theme_manager._ensure_loaded()
    tid = next(iter(theme_manager.list_themes()))
    monkeypatch.setattr(theme_manager, "get_current_theme_id", lambda: tid)
    own = theme_manager.get_theme(tid)
    assert own and own.get("colors")
    assert theme_manager.get_current_colors() == own["colors"]


def test_optional_color_is_restored_when_next_theme_omits_it(monkeypatch):
    from plugins.qt_frontend.utils import design_tokens

    class TestColors(design_tokens.Colors):
        _cached_theme_items = None

    theme = {"tag_green": "#123456", "text_primary": "#333333"}
    monkeypatch.setattr(design_tokens, "current_theme", lambda: theme)
    monkeypatch.setattr(design_tokens, "_apply_tooltip_style", lambda: None)
    TestColors.refresh()
    assert TestColors.TAG_GREEN == "#123456"
    del theme["tag_green"]
    TestColors.refresh()
    assert TestColors.TAG_GREEN == design_tokens._THEME_TOKEN_DEFAULTS["TAG_GREEN"]


def test_theme_gap_never_breaks_cards_or_leaks_prior_palette(monkeypatch, theme_manager):
    from plugins.qt_frontend.utils import design_tokens

    # 关闭主题插件和新实例注册之间可能暂时没有任何主题。
    monkeypatch.setattr(theme_manager, "_themes", {})
    monkeypatch.setattr(theme_manager, "_themes_loaded", True)
    monkeypatch.setattr(theme_manager, "get_current_theme_id", lambda: "demo")
    monkeypatch.setattr(design_tokens.Colors, "TEXT_ACCENT", "#010203")
    initial = theme_manager.get_current_colors()
    assert set(_REQUIRED) <= initial.keys()
    assert initial["accent"] == design_tokens._THEME_TOKEN_DEFAULTS["TEXT_ACCENT"]
    initial["accent"] = "#000000"
    partial = {"text_primary": "white"}
    theme_manager._themes["demo"] = {"colors": partial}
    colors = theme_manager.get_current_colors()
    assert colors["text_primary"] == "white" and colors["accent"] != "#000000"
    assert partial == {"text_primary": "white"}
    complete = {**colors, "accent": "#456789"}
    theme_manager._themes["demo"] = {"colors": complete}
    assert theme_manager.get_current_colors() is complete
