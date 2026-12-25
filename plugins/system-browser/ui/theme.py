"""提取工作台的 Web 界面主题。"""


def _ctx(owner=None) -> dict:
    """从 owner 拉取最新 UI 上下文（无则空 dict）。"""
    provider = getattr(owner, "_context_provider", None)
    if provider is None:
        return {}
    try:
        return provider() or {}
    except Exception:
        return {}


def theme_colors(owner):
    from app.plugins.sdk import isDarkTheme

    ctx = _ctx(owner) or {}
    return {
        "dark": bool(ctx.get("is_dark", isDarkTheme())),
        "font": ctx.get("font_family") or "",
        "size": ctx.get("font_size") or 14,
    }
