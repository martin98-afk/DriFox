"""主题预览用例独立的主题索引，避免首次扫描覆盖样例或复用上次的深浅判断。"""

from pathlib import Path

from plugins.qt_frontend.utils.theme_manager import ThemeManager
from plugins.qt_frontend.widgets.cards.settings import theme_style_card

BUILTIN_THEMES = Path(__file__).resolve().parents[2] / "plugins/system-themes/themes"


def isolated_theme_manager(monkeypatch, module):
    """固定随包主题来源，仅替换待测模块持有的索引。"""
    with monkeypatch.context() as patch:
        patch.setattr(ThemeManager, "_instance", None)
        manager = ThemeManager()
    monkeypatch.setattr(manager, "_theme_source_dirs", lambda: [BUILTIN_THEMES])
    monkeypatch.setattr(module, "theme_manager", manager)
    return manager


def collect_preview(monkeypatch, backgrounds, mode="dark"):
    manager = isolated_theme_manager(monkeypatch, theme_style_card)
    manager._themes_loaded = True
    manager._themes["preview"] = {
        "name": "预览测试",
        "id": "preview",
        "mode": mode,
        "window": {"gradient_start": "#111111", "gradient_end": "#222222"},
        "colors": {"accent": "#66c6ff"},
        "backgrounds": backgrounds,
    }
    (entry,) = theme_style_card.collect_theme_entries(mode == "light")
    assert entry["id"] == "preview"
    return entry
