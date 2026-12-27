# -*- coding: utf-8 -*-
"""设计令牌 → CSS 变量。

页面**不写死任何颜色、圆角、时长**。主题切换时宿主只重写这份变量
（`window.__applyTheme`），不重建文档，页面与 QWidget 卡片同一帧换肤。

三层变量：

1. **语义层**（组件库与插件直接消费）：`--surface` / `--text` / `--accent` ……
2. **主题全量层**：`--theme-<键名>`，主题 colors 段逐键导出（下划线转中划线），
   要用冷门主题键时直接 `var(--theme-xxx)`，不必改本文件。
3. **节奏层**：间距、圆角、字重、时长、缓动、阴影。圆角与时长取 SDK 的
   `BorderRadius` / `Animations`，保证 Web 侧与 Qt 侧同源。

「减少动态效果」开启时所有时长归零，组件库的过渡自动失效。
"""

from __future__ import annotations

from drifox_zero.sdk import (
    Animations,
    BorderRadius,
    Colors,
    opaque_surface_color,
    scale_font_size,
    theme_manager,
)

# 语义层：(变量名, 主题键, 兜底值)
_SEMANTIC = (
    ("--panel", "card_bg_solid", "rgba(33,33,38,250)"),
    ("--border", "border", "#3d3d3d"),
    ("--border-strong", "border_accent", "#f59e0b"),
    ("--text", "text_primary", "#ffffff"),
    ("--text-secondary", "text_secondary", "rgba(255,255,255,.5)"),
    ("--text-muted", "text_muted", "rgba(255,255,255,.35)"),
    ("--accent", "accent", "#f59e0b"),
    ("--accent-warm", "accent_warm", "#f59e0b"),
    ("--hover", "hover_bg", "rgba(255,255,255,.08)"),
    ("--hover-strong", "hover_bg_strong", "rgba(255,255,255,.12)"),
    ("--selected", "selected_bg", "rgba(255,255,255,.14)"),
    ("--divider", "divider_color", "rgba(255,255,255,.06)"),
    ("--highlight", "search_highlight", "#C9A85C"),
    ("--scroll-thumb", "scrollbar_handle_bg", "rgba(255,255,255,.20)"),
    ("--scroll-thumb-hover", "scrollbar_handle_hover_bg", "rgba(255,255,255,.30)"),
    # 状态色：关态必须中性灰，用主题色会在绿/蓝主题下被误读成「正常」
    ("--ok", "status_info", "#5fd18c"),
    ("--warn", "accent_warm", "#f0a52a"),
    ("--danger", "status_danger_bg", "#e05252"),
    ("--archive", "status_archive_bg", "#8b5cf6"),
)

# 间距阶梯（px）：相邻档位约 1.5 倍，层级可辨且不跳
_SPACING = (4, 8, 12, 16, 20, 24, 32, 40)
# 字重阶梯：层级只靠字重、字号、字距与留白，不加渐变与厚阴影
_WEIGHTS = (("regular", 400), ("medium", 500), ("semibold", 600), ("bold", 700))
# 阴影只给浮层（菜单/抽屉/Toast），内嵌卡片靠边框分层
_SHADOWS = (
    ("--shadow-sm", "0 1px 2px rgba(0,0,0,.16)"),
    ("--shadow-md", "0 6px 18px rgba(0,0,0,.26)"),
    ("--shadow-lg", "0 14px 40px rgba(0,0,0,.38)"),
)
# QEasingCurve 的三次贝塞尔近似（对应 Animations 的 OutCubic / OutQuad / InCubic）
_EASE = (
    ("--ease-enter", "cubic-bezier(.215,.61,.355,1)"),
    ("--ease-exit", "cubic-bezier(.25,.46,.45,.94)"),
    ("--ease-hover", "cubic-bezier(.25,.46,.45,.94)"),
    ("--ease-in", "cubic-bezier(.55,.06,.68,.19)"),
)

def is_dark() -> bool:
    """当前生效深浅（决定 color-scheme 与下沉层底色方向）"""
    return not theme_manager.is_light_theme()

def color_scheme() -> str:
    """`color-scheme`：原生 select / 滚动条 / 输入控件跟着走深浅"""
    return "dark" if is_dark() else "light"

def _theme() -> dict:
    try:
        return theme_manager.get_current_colors() or {}
    except Exception:  # noqa: BLE001 - 主题未就绪时按空表走兜底值
        return {}

def _knob_color() -> str:
    """开关滑块色：accent 很亮（如纯白主题）时用深色滑块，否则白色

    轨道跟 accent 走，滑块必须和轨道拉开明度差，否则整个开关糊成一块。
    """
    accent = str(_theme().get("accent", "#f59e0b")).strip().lstrip("#")
    if len(accent) == 3:
        accent = "".join(c * 2 for c in accent)
    try:
        r, g, b = int(accent[0:2], 16), int(accent[2:4], 16), int(accent[4:6], 16)
    except (ValueError, IndexError):
        return "#ffffff"
    return "#1b1c20" if 0.2126 * r + 0.7152 * g + 0.0722 * b > 200 else "#ffffff"

def _surface() -> str:
    """浮层实底色（菜单 / 抽屉 / Toast）：与能力管理页同源，必须不透光。"""
    try:
        return opaque_surface_color(
            fg=Colors.CARD_BG.format(alpha=255), alpha=230, backdrop=Colors.CONTENT_BG
        ).name()
    except Exception:  # noqa: BLE001
        return "#212126"

def _panel_solid() -> str:
    """侧栏面板视觉底色（不透明合成）：吸顶行用它遮住滚动内容。

    宿主侧栏 = sidebar 背景色（若启用）叠窗口底，否则 CARD_BG alpha=150 叠
    窗口底。用 --panel（card_bg_solid）会与面板底色差一档，形成浅色块。
    """
    try:
        from drifox_zero.sdk import rgba_to_qcolor as _rgba_to_qcolor

        bgs = theme_manager.get_theme_backgrounds(theme_manager.get_current_theme_id()) or {}
        sb = bgs.get("sidebar") or {}
        if sb.get("enabled", True) and sb.get("color"):
            c = _rgba_to_qcolor(str(sb["color"]))
            if c.isValid():
                return opaque_surface_color(
                    str(sb["color"]), c.alpha(), Colors.CONTENT_BG
                ).name()
        return opaque_surface_color(
            Colors.CARD_BG.format(alpha=255), 150, Colors.CONTENT_BG
        ).name()
    except Exception:  # noqa: BLE001
        return "#212126"

def _motion() -> dict[str, str]:
    """时长阶梯（ms）：关闭动效时全部归零，组件过渡自动失效"""
    durations = {
        "--dur-press": Animations.PRESS_MS,
        "--dur-hover": Animations.HOVER_MS,
        "--dur-exit": Animations.EXIT_MS,
        "--dur-enter": Animations.ENTER_MS,
        "--dur-slow": Animations.SLOW_MS,
    }
    if not Animations.motion_enabled():
        return {name: "0ms" for name in durations}
    return {name: f"{value}ms" for name, value in durations.items()}

def theme_css() -> str:
    """当前主题 → `:root` 变量串"""
    theme = _theme()
    pairs: list[tuple[str, str]] = [
        ("--surface", _surface()),
        ("--panel-solid", _panel_solid()),
        ("--switch-knob", _knob_color()),
    ]
    pairs += [(name, str(theme.get(key, fallback))) for name, key, fallback in _SEMANTIC]
    # 下沉层：深色用微亮、浅色用微暗，都是「比内容区低一层」的语义
    pairs.append(("--sunken", "rgba(255,255,255,.035)" if is_dark() else "rgba(0,0,0,.03)"))
    # 主题全量层：插件要用冷门主题键时直接 var(--theme-xxx)
    pairs += [(f"--theme-{key.replace('_', '-')}", str(value)) for key, value in sorted(theme.items())]
    # 节奏层
    pairs += [(f"--sp-{index}", f"{size}px") for index, size in enumerate(_SPACING, start=1)]
    pairs += [(f"--fw-{name}", str(weight)) for name, weight in _WEIGHTS]
    pairs += list(_SHADOWS) + list(_EASE) + sorted(_motion().items())
    body = "; ".join(f"{name}: {value}" for name, value in pairs)
    return f":root {{ {body}; {BorderRadius.CSS_VARS} }}"

def font_css() -> str:
    """用户字号 + 字体家族 → body 文字基准（与 QWidget 侧同源）。

    Qt 的系统字体名可能是 Web 引擎无法解析的内部别名。保留用户首选字体，
    依次回退到系统界面和中文无衬线字体，避免标题与时间回退到衬线体。
    """
    import json

    from drifox_zero.sdk import global_font_family

    preferred = json.dumps(global_font_family(), ensure_ascii=False)
    families = (
        f'{preferred}, -apple-system, system-ui, "PingFang SC", "Microsoft YaHei UI", "Noto Sans CJK SC", sans-serif'
    )
    return f"body {{ font-family: {families}; font-size: {scale_font_size(13)}px; }}"


def theme_block() -> str:
    """完整主题样式块（首帧注入与热刷新共用同一份）"""
    return theme_css() + "\n" + font_css()
