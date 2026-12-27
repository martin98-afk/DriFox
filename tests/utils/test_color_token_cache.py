"""绘制代码修改 QColor 的透明度时不能影响后续读者。"""

from plugins.qt_frontend.utils import design_tokens


def test_repeated_rgba_returns_independent_colors():
    parse = design_tokens.qcolor_from_token
    text = "rgba(12, 35, 66, 0.4)"
    first = parse(text)
    first.setAlpha(17)
    assert parse(text).getRgb() == (12, 35, 66, 102)
    assert parse("rgb(9, 12, 300)").getRgb() == (9, 12, 255, 255)
    assert parse("#abc").name() == "#aabbcc"


def test_update_in_place_refreshes_theme(monkeypatch):
    class Palette(design_tokens.Colors):
        _cached_theme_items = None

    theme = {"text_primary": "#12abcd"}
    monkeypatch.setattr(design_tokens, "current_theme", lambda: theme)
    Palette.refresh()
    assert Palette.TEXT_PRIMARY == "#12abcd"
    snapshot = Palette._cached_theme_items
    Palette.refresh()
    assert Palette._cached_theme_items is snapshot
    theme["text_primary"] = "#987654"
    Palette.refresh()
    assert Palette.TEXT_PRIMARY == "#987654"
