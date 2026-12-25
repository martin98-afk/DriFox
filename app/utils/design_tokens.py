# -*- coding: utf-8 -*-
"""
统一的设计系统 - Design Tokens 和样式常量
所有 UI 组件应引用此模块以保持视觉一致性

主题完全从 app/themes/ 目录读取，不硬编码主题数据
"""

import ctypes
import sys
from typing import TYPE_CHECKING, Optional

from PyQt5.QtCore import QEasingCurve, QPropertyAnimation, QSize, pyqtSlot

if TYPE_CHECKING:
    from PyQt5.QtGui import QColor


# ─── 字体/字号缓存 ──────────────────────────────────────────
# 渲染热路径中 scale_font_size 每帧调用 15-50 次，
# get_font_family_css / _get_global_font 同样高频。
# 字体设置仅在用户更改配置时变化，缓存后在设置变更时失效即可。
_cached_font_family: str | None = None
_cached_font_size_key: str | None = None
_cached_font_size_delta: int = 0
_cached_font_size_base: int = 14


def invalidate_font_cache() -> None:
    """字体/字号缓存失效（在设置变更回调中调用）

    同时清掉 markdown 渲染器的两层 HTML 结果缓存：它们的产出内联了字号与
    字体（font-size / font-family 写在 style 属性里，不是 QSS），只清本模块的
    字体缓存不会让已缓存的 HTML 失效。约定与 `_ICON_PIXMAP_CACHE` 一致：
    缓存 key 不含配置时，由配置变更入口负责清理。
    """
    global _cached_font_family, _cached_font_size_key, _cached_font_size_delta, _cached_font_size_base
    _cached_font_family = None
    _cached_font_size_key = None
    _cached_font_size_delta = 0
    _cached_font_size_base = 14
    # markdown 渲染结果缓存：工具块的 <pre> 内联了全局字体（render_helpers）
    # 与字号，缓存 key 不含这两项 → 不清则切字体后工具输出仍是旧字体。
    try:
        from app.widgets.card_render_core import _render_markdown_to_html_cached_impl

        _render_markdown_to_html_cached_impl.cache_clear()
    except Exception:
        pass
    try:
        from app.widgets.markdown_block_viewer import _HTML_PREFIX_CACHE, _TEXT_BLOCK_CACHE

        _HTML_PREFIX_CACHE.clear()
        _TEXT_BLOCK_CACHE.clear()
    except Exception:
        # 渲染器尚未导入（早期启动）或环境无 Qt：静默跳过，不影响字体缓存语义
        pass


def system_font_family() -> str:
    """系统界面字体；Windows 的菜单字体能正确解析本地化字体。"""
    from PyQt5.QtGui import QFontDatabase, QGuiApplication
    from PyQt5.QtWidgets import QApplication

    if not isinstance(QGuiApplication.instance(), QGuiApplication):
        return "sans-serif"
    if sys.platform == "win32" and isinstance(QGuiApplication.instance(), QApplication):
        return QApplication.font("QMenu").family()
    return QFontDatabase.systemFont(QFontDatabase.GeneralFont).family()


def _get_global_font() -> str:
    """当前界面字体族名（用户设置优先，缺省用系统字体）。

    插件拼样式表时用；SDK 里以 global_font_family 导出。
    QSS 里的字体族必须显式写出，部分控件会被父级 QSS 覆盖。
    """
    global _cached_font_family
    if _cached_font_family is None:
        from app.utils.config import Settings

        _cached_font_family = Settings.get_instance().ui_font_family.value or system_font_family()
    return _cached_font_family


def chat_font_family() -> str:
    """正文独立选取字体，沿用旧版保存的字体。"""
    from app.utils.config import Settings

    return Settings.get_instance().llm_font_family.value or system_font_family()


def chat_font_css() -> str:
    return f"font-family: '{chat_font_family()}';"


def _get_font_family_css() -> str:
    """懒导入 get_font_family_css，避免 app.utils.utils 模块级加载（含 pypinyin 等重型包）"""
    from app.utils.utils import get_font_family_css

    return get_font_family_css()


# 界面字号档位：delta 键（-5px..+10px，步进 1），base 恒 14，实际字号 = 14 + delta
FONT_SIZE_OPTIONS = {str(d): {"delta": d, "base": 14} for d in range(-5, 11)}

# 旧档位键（small/medium/large/superlarge）→ delta 键迁移映射
_LEGACY_FONT_SIZE_KEYS = {"small": "-1", "medium": "0", "large": "2", "superlarge": "4"}

# 旧档位标签 → 实际像素字号（base 字段）：保留旧插件对 font_size 的硬编码假设
#   旧 small base=13, medium base=14, large base=16, superlarge base=18
# 新结构 base 恒 14，实际像素值 = 14 + delta；新 ctx.font_size 在数值上与旧 base 一致
# （delta=-1→13 / 0→14 / 2→16 / 4→18）。
# 旧插件若硬编码按 label 取值（如按 "large" 字符串触发"大"模式），
# 可用本表 + get_legacy_font_size_px() 兜底，label 未知返回 None。
_LEGACY_FONT_SIZE_PIXELS = {"small": 13, "medium": 14, "large": 16, "superlarge": 18}


def get_legacy_font_size_px(label: str) -> int | None:
    """按旧档位标签返回"小/中/大/超大"对应的实际像素字号

    新插件请读 ctx.font_size（实际像素值）或迭代 FONT_SIZE_OPTIONS（delta 键）。
    旧插件若硬编码按 small=13/medium=14/large=16/superlarge=18 计算行高/图标，
    可用本函数兜底，标签未知返回 None。
    """
    return _LEGACY_FONT_SIZE_PIXELS.get(label)


# 默认档位（对应旧 superlarge：14+4=18px）；配置键不在 FONT_SIZE_OPTIONS 范围时兜底到此值
_DEFAULT_FONT_SIZE_KEY = "4"


def get_ui_font_size_key() -> str:
    global _cached_font_size_key, _cached_font_size_delta, _cached_font_size_base
    if _cached_font_size_key is not None:
        return _cached_font_size_key
    try:
        from app.utils.config import Settings

        key = Settings.get_instance().ui_font_size.value
    except Exception:
        key = _DEFAULT_FONT_SIZE_KEY
    # 旧配置值迁移兜底（validator correct 已处理，此处双保险）
    key = _LEGACY_FONT_SIZE_KEYS.get(key, key)
    if key not in FONT_SIZE_OPTIONS:
        key = _DEFAULT_FONT_SIZE_KEY
    _cached_font_size_key = key
    _cached_font_size_delta = FONT_SIZE_OPTIONS[key]["delta"]
    _cached_font_size_base = FONT_SIZE_OPTIONS[key]["base"]
    return key


def get_ui_font_size() -> int:
    """获取当前配置的基础字体大小（未缩放）"""
    get_ui_font_size_key()  # 确保缓存已填充
    return _cached_font_size_base


def scale_font_size(size: int) -> int:
    # 确保缓存已填充（首次调用时），后续直接用缓存值
    """按用户字号设置缩放字体尺寸（最小 8px）。

    插件自绘界面时用：scale_font_size(14) 得到当前应显示的像素值。
    不要硬编码 px——用户改字号后硬编码不会跟随。
    """
    if _cached_font_size_key is None:
        get_ui_font_size_key()
    return max(8, int(size) + _cached_font_size_delta)


def scale_icon_size(size: int) -> int:
    """图标大小随系统字体缩放

    使用与字体相同的 delta 缩放量，保证图标与文字比例协调。
    """
    if _cached_font_size_key is None:
        get_ui_font_size_key()
    return max(8, int(size) + _cached_font_size_delta)


def font_size_css(size: int) -> str:
    """返回可拼进样式表的 font-size 片段（已按用户字号缩放）。

    例：QLabel.setStyleSheet(font_size_css(14)) → 'font-size: 16px;'。
    """
    return f"font-size: {scale_font_size(size)}px;"


def set_style_sheet_if_changed(widget, css: str) -> None:
    """setStyleSheet 的同串短路（Qt5 自己不做）

    Qt5 每次 setStyleSheet 都会让 QStyleSheetStyle 重建并 repolish 整棵子树，
    对**完全相同**的样式串也不例外（实测 1200 控件子树单次约 26ms）。全树字号
    应用 / 外观刷新会反复重写同样的串：设置卡首次显示后的一次外观刷新里
    194 次 setStyleSheet 占 230ms，其中 97 次来自本模块且绝大多数是同串重写。
    主题/字号真变化时会走到不同串，届时自然生效，无需额外失效逻辑。
    """
    if css != widget.styleSheet():
        widget.setStyleSheet(css)


def apply_font_size_to_widget(widget, base_size: int = 14):
    """递归设置 widget 及其所有子控件的字体像素大小

    用于解决 qfluentwidgets 组件字体不随配置变化的问题。
    qfluentwidgets 的 QSS 使用硬编码字体大小（如 font: 14px），
    setFont() 无法覆盖，必须通过 stylesheet 强制覆盖。

    Args:
        widget: 要设置字体的 widget
        base_size: 基础字体大小（会经过 scale_font_size 缩放）
    """
    from PyQt5.QtWidgets import QWidget

    scaled = scale_font_size(base_size)
    content_scaled = scale_font_size(11)
    font_family = _get_global_font()

    # ── 单次遍历，同时完成：setFont + 按类型分类 ──
    # 替代之前 4 次独立 findChildren（QWidget / SettingCard / ExpandSettingCard / SwitchButton）
    from qfluentwidgets.components.settings.setting_card import SettingCard
    from qfluentwidgets.components.settings.expand_setting_card import ExpandSettingCard
    from qfluentwidgets.components.widgets.switch_button import SwitchButton
    from qfluentwidgets.components.widgets.info_badge import InfoBadge

    setting_cards = []
    switches = []
    expand_cards = []
    # findChildren 不含 widget 自身；若 widget 自身就是 ExpandSettingCard（如直接对一张 OptionsSettingCard 调），
    # 仍需进 expand_cards 处理链，所以候选集合里把 widget 自身也带上
    _seen: set = set()
    candidates = [widget]
    candidates.extend(widget.findChildren(QWidget))

    for child in candidates:
        if id(child) in _seen:
            continue
        _seen.add(id(child))
        # 角标不跟随正文字号：InfoBadge 是图标级微排版，qfluentwidgets 构造时固定
        # setFont(11)，其 qss 只有 padding/color（无 font-size），一旦被下面统一
        # setFont 覆盖，胶囊会按正文字号撑大（UI.FontSize=5 时 11px→19px，宽度
        # 44px 挂到 28px 按钮上盖住相邻图标）。这里钉回 11px，幂等。
        if isinstance(child, InfoBadge):
            bf = child.font()
            if bf.pixelSize() != 11:
                bf.setPixelSize(11)
                child.setFont(bf)
            continue
        # setFont 覆盖递归字体
        # [PERF] 仅当像素大小/字族与目标不一致时才 setFont：
        # 全树可达数千控件（长会话消息卡），无变化时 setFont 仍触发
        # Qt 内部样式重算（实测 5786 次 ≈ 200ms），跳过可大幅提速。
        cf = child.font()
        if cf.pixelSize() == scaled and cf.family() == font_family:
            pass
        else:
            cf.setPixelSize(scaled)
            cf.setFamily(font_family)
            child.setFont(cf)

        # 分类：后续 stylesheet 覆盖仅对特定类型执行
        if isinstance(child, SettingCard):
            setting_cards.append(child)
        if isinstance(child, SwitchButton):
            switches.append(child)
        if isinstance(child, ExpandSettingCard):
            expand_cards.append(child)

    # ── SettingCard / ExpandSettingCard ──
    # ExpandSettingCard 继承 SettingCard，已被 setting_cards 包含
    for card in setting_cards:
        set_style_sheet_if_changed(card.titleLabel, f"QLabel {{ font-size: {scaled}px; font-family: '{font_family}'; }}")
        set_style_sheet_if_changed(
            card.contentLabel,
            f"QLabel#contentLabel {{ font-size: {content_scaled}px; font-family: '{font_family}'; }}",
        )

        # ExpandSettingCard 内部的 HeaderSettingCard 需额外覆盖
        if isinstance(card, ExpandSettingCard):
            if hasattr(card, "card") and hasattr(card.card, "titleLabel"):
                set_style_sheet_if_changed(
                    card.card.titleLabel,
                    f"QLabel#titleLabel {{ font-size: {scaled}px; font-family: '{font_family}'; }}",
                )
            if hasattr(card, "card") and hasattr(card.card, "contentLabel"):
                set_style_sheet_if_changed(
                    card.card.contentLabel,
                    f"QLabel#contentLabel {{ font-size: {content_scaled}px; font-family: '{font_family}'; }}",
                )

    # ── ExpandSettingCard / OptionsSettingCard QSS 硬编码覆盖 ──
    # qfluentwidgets 的 EXPAND_SETTING_CARD QSS 硬编码：
    #   QLabel#titleLabel   { font: 14px --FontFamilies; ... }
    #   QLabel#contentLabel { font: 11px --FontFamilies; ... }
    # specificity (1,0,1) 压过 setFont；与同 specificity 规则 cascade 时
    # `font:` shorthand 会胜出我们的 `font-size:` 单属性。
    # 唯一可靠修复：在内层 widget 自身的 stylesheet 末尾追加带 `!important` 的规则，
    # 并用 marker 防重入。
    # 范围：
    #   - inner HeaderSettingCard：覆盖 inner.titleLabel / inner.contentLabel（卡片头）
    #   - ExpandSettingCard 自身：覆盖 OptionsSettingCard.choiceLabel
    #     （choiceLabel.parent 是 OptionsSettingCard，不走 inner.card 的 cascade，
    #      必须在自身追加规则才能命中）
    override_marker = "/* drifox_font_override */"
    inner_title_rule = (
        f"QLabel#titleLabel {{ font-size: {scaled}px !important; font-family: '{font_family}' !important; }}"
    )
    inner_content_rule = (
        f"QLabel#contentLabel {{ font-size: {content_scaled}px !important; font-family: '{font_family}' !important; }}"
    )
    for ec in expand_cards:
        # 1) inner HeaderSettingCard 的 QSS 覆盖（影响 inner.titleLabel / inner.contentLabel）
        inner = getattr(ec, "card", None)
        if inner is not None:
            old_inner = inner.styleSheet() or ""
            if override_marker not in old_inner:
                inner.setStyleSheet(
                    old_inner.rstrip() + "\n" + override_marker + "\n" + inner_title_rule + "\n" + inner_content_rule
                )

        # 2) ExpandSettingCard 自身的 QSS 覆盖（命中 choiceLabel）
        old_self = ec.styleSheet() or ""
        if override_marker not in old_self:
            ec.setStyleSheet(old_self.rstrip() + "\n" + override_marker + "\n" + inner_title_rule)

    # ── SwitchButton ──
    for switch in switches:
        set_style_sheet_if_changed(
            switch, f"SwitchButton>QLabel {{ font-size: {scaled}px; font-family: '{font_family}'; }}"
        )


def current_theme() -> dict:
    """获取当前主题的扁平 colors 字典"""
    from app.utils.theme_manager import theme_manager

    return theme_manager.get_current_colors()






# ============ 发光预设（glow presets）============
# 每个预设一组 token，**只控制发光强度（ambient/primary/unfocused）**，
# **不控制颜色** —— 颜色由主题 yaml 自己的 `input_focus_border` 决定。
# 主题 yaml 中通过 `input_glow_preset: "breath"` 切换；不写则用类级默认值（保留原观感）。
#
# 设计原则：
# - subtle  : 淡光，alpha 最低 + blur 最小，金属边缘的微弱反射
# - breath  : 聚焦光 + 失焦态微光，焦点切换如"由弱到强"，奢华感来自持续呼吸
# - platinum: 冷白金，去除暖色印象，最现代
# - ember   : 四档中最亮（强度高），给习惯高调观感的用户
#
# 字段顺序：先填 INPUT_GLOW_AMBIENT_* 后填 UNFOCUSED_* —— 前者控制聚焦态光效强度，
# 后者决定失焦态是否保留微光。颜色一律跟随主题的 `input_focus_border`。
GLOW_PRESETS = {
    "subtle": {
        "input_glow_primary_alpha": 0,
        "input_glow_primary_blur": 0,
        "input_glow_ambient_alpha": 35,
        "input_glow_ambient_blur": 18,
        "input_glow_unfocused_ambient_alpha": 0,
        "input_glow_unfocused_ambient_blur": 0,
    },
    "breath": {
        "input_glow_primary_alpha": 0,
        "input_glow_primary_blur": 0,
        "input_glow_ambient_alpha": 65,
        "input_glow_ambient_blur": 30,
        "input_glow_unfocused_ambient_alpha": 38,
        "input_glow_unfocused_ambient_blur": 30,
    },
    "platinum": {
        "input_glow_primary_alpha": 0,
        "input_glow_primary_blur": 0,
        "input_glow_ambient_alpha": 55,
        "input_glow_ambient_blur": 26,
        "input_glow_unfocused_ambient_alpha": 0,
        "input_glow_unfocused_ambient_blur": 0,
    },
    "ember": {
        "input_glow_primary_alpha": 0,
        "input_glow_primary_blur": 0,
        "input_glow_ambient_alpha": 70,
        "input_glow_ambient_blur": 30,
        "input_glow_unfocused_ambient_alpha": 18,
        "input_glow_unfocused_ambient_blur": 20,
    },
}


# ============ 颜色系统 ============
class Colors:
    """颜色 Token - 动态从 ThemeManager 读取"""

    # 缓存：记录上一次实际刷新的主题条目，避免 100+ 次冗余调用
    # 同一个主题文件加载期内，Colors.refresh() 只执行一次有效刷新
    _cached_theme_items: Optional[frozenset] = None

    # 默认值（fallback，用于主题未加载时）
    CARD_BG = "rgba(33, 33, 38, {alpha})"
    CARD_BG_SOLID = "rgba(33, 33, 38, 250)"
    CONTENT_BG = "#2a2a2e"
    BORDER = "#3d3d3d"
    BORDER_ACCENT = "#f59e0b"
    TEXT_PRIMARY = "#ffffff"
    TEXT_SECONDARY = "rgba(255, 255, 255, 0.5)"
    TEXT_SECONDARY_HOVER = "rgba(255, 255, 255, 0.8)"
    TEXT_ACCENT = "#f59e0b"
    TEXT_MUTED = "#888888"
    TAB_ACTIVE_BG = "rgba(102, 198, 255, 0.3)"
    TAB_INACTIVE = "rgba(255, 255, 255, 0.5)"
    TAB_HOVER_BG = "rgba(255, 255, 255, 0.1)"
    HOVER_BG = "rgba(255, 255, 255, 0.08)"
    SELECTED_BG = "rgba(102, 198, 255, 0.35)"

    # 组件级颜色
    USER_CARD_BG = "rgba(27, 42, 67, 150)"
    USER_CARD_ACCENT = "#9FC3FF"
    USER_CARD_TEXT = "#F4F7FD"
    USER_CARD_MUTED = "#B4C2D9"
    ASSISTANT_CARD_BG = "rgba(45, 30, 20, 150)"
    ASSISTANT_CARD_ACCENT = "#D35400"
    ASSISTANT_CARD_TEXT = "#FFD4B8"
    ASSISTANT_CARD_MUTED = "#8FA4C2"
    AGENT_BTN_TEXT = "#8FA4C2"
    AGENT_BTN_TEXT_ACTIVE = "#C9A85C"
    AGENT_BTN_BG_ACTIVE = "rgba(201, 168, 92, 0.2)"
    AGENT_BTN_SEPARATOR = "rgba(60, 75, 95, 150)"
    INPUT_BG_START = "rgba(18, 24, 34, 150)"
    INPUT_BG_END = "rgba(24, 31, 45, 150)"
    INPUT_FOCUS_BG_START = "rgba(22, 29, 41, 220)"
    INPUT_FOCUS_BG_END = "rgba(28, 36, 50, 220)"
    INPUT_TEXT = "#F2F6FF"
    INPUT_FOCUS_TEXT = "#FFFFFF"
    INPUT_BORDER = "#2B3850"
    INPUT_FOCUS_BORDER = "#C9A85C"
    INPUT_PLACEHOLDER = "rgba(242, 246, 255, 0.4)"

    # 聚焦发光 halo cascade — 各主题可单独微调 alpha / blur，
    # 实现"主光 → 环境光晕"的个性化光效。
    # 默认值取自 Shadows.GLOW_PRIMARY / GLOW_AMBIENT。
    GLOW_PRIMARY_ALPHA = 195
    GLOW_PRIMARY_BLUR = 26
    GLOW_AMBIENT_ALPHA = 110
    GLOW_AMBIENT_BLUR = 36

    # 输入卡双层 halo：主光（紧致） + 环境光（弥散）
    # 输入卡自带主光 + wrapper 带环境光，叠加形成"核心亮→柔光晕开"层次
    INPUT_GLOW_PRIMARY_BLUR = 18
    INPUT_GLOW_PRIMARY_ALPHA = 220
    INPUT_GLOW_AMBIENT_BLUR = 42
    INPUT_GLOW_AMBIENT_ALPHA = 80

    # 失焦态发光（默认 0 = 失焦完全关闭；glow preset 如 breath 会改写）
    # 失焦态保留微光能营造"持续呼吸"的奢华感，焦点切换不再是硬开关
    INPUT_GLOW_UNFOCUSED_AMBIENT_BLUR = 0
    INPUT_GLOW_UNFOCUSED_AMBIENT_ALPHA = 0

    # 底部工具栏条（与输入卡片解耦的第二张卡，独立 token 以便主题分别调控）
    TOOLBAR_STRIP_BG = "rgba(24, 31, 45, 150)"
    TOOLBAR_STRIP_BORDER = "#2B3850"

    # 标题栏雾化遮罩（scrim）：标题栏透明、直接叠在壁纸上，前景色只跟主题明暗走，
    # 壁纸局部亮暗与主题相反时（浅色主题撞上深色天空）对比度会跌到 1:1 附近。
    # 留空 = 按明暗自动取默认（浅色白雾 / 深色黑雾）；主题可写
    # `titlebar_scrim: rgba(...)` 覆盖，alpha 建议 ≥ 0.5。
    TITLEBAR_SCRIM = ""

    # 实时卡片色
    REALTIME_BORDER = "#4a90d9"
    REALTIME_ACCENT = "#7dd3fc"
    REALTIME_ACCENT_WARM = "#fbbf24"
    REALTIME_SUCCESS = "#34d399"
    REALTIME_ERROR = "#f87171"
    REALTIME_BG = "rgba(18, 28, 48, 242)"
    REALTIME_TEXT = "#f3f6fc"
    REALTIME_TEXT_SECONDARY = "rgba(226, 235, 249, 0.7)"
    REALTIME_TAG_BG = "rgba(125, 211, 252, 0.15)"
    REALTIME_TAG_BORDER = "rgba(125, 211, 252, 0.3)"

    # 系统卡片色
    SYSTEM_BORDER = "#3d4a60"
    SYSTEM_ACCENT = "#66c6ff"

    # 搜索高亮 / 命令参数名强调色（文字色，必须与所在背景高对比）
    # 独立语义 token：禁止挪用 SEND_BTN_START（按钮渐变底色，受按钮上白色 icon
    # 约束，深色主题会被调暗成深灰 → 黑底黑字不可读，true-black 曾踩此坑）
    SEARCH_HIGHLIGHT = "#C9A85C"

    # 发送按钮
    SEND_BTN_START = "#C9A85C"
    SEND_BTN_END = "#B8956A"
    SEND_BTN_HOVER_START = "#D4B878"
    SEND_BTN_HOVER_END = "#C9A060"
    # 按钮圆角半径（主题可覆盖）：≥ 短边一半时呈正圆；代码侧会再按短边钳制。
    # 20 = 34px 历史尺寸下 min(20,17)=17 视觉不变；40px 工具栏圆钮下正圆。
    SEND_BTN_RADIUS = 20

    # 时间线
    TIMELINE_NODE = "#5A5A5A"
    TIMELINE_NODE_HOVER = "#6BA3FF"
    TIMELINE_NODE_VISIBLE = "#00FF7F"
    TIMELINE_NODE_SELECTED = "#FFA500"
    TIMELINE_LINE = "#3A3A3A"
    TIMELINE_LINE_PROGRESS = "#00FF7F"

    # 上下文圆环
    RING_NORMAL = "#5aa9ff"
    RING_WARNING = "#f6c453"
    RING_DANGER = "#ff6b6b"
    RING_COMPACTED = "#9b59b6"

    # 分支标签
    BRANCH_LABEL_BG = "rgba(102, 198, 255, 0.15)"
    BRANCH_LABEL_BORDER = "rgba(102, 198, 255, 0.3)"

    # 窗口淡背景色
    WINDOW_BG = "rgba(102, 198, 255, 0.04)"

    # ── 全局 UI 基底 ──────────────────────────────────
    TOOLBAR_BG = "rgba(255, 255, 255, 0.05)"
    DIVIDER_COLOR = "rgba(255, 255, 255, 0.06)"
    HOVER_BG_STRONG = "rgba(255, 255, 255, 0.10)"
    SCROLLBAR_HANDLE_BG = "rgba(255, 255, 255, 0.20)"
    SCROLLBAR_HANDLE_HOVER_BG = "rgba(255, 255, 255, 0.30)"
    CARD_PLACEHOLDER_TEXT = "#8FA4C2"

    # ── 卡片级语义色 ──────────────────────────────────
    BUTTON_TEXT_ON_ACCENT = "#1A1F2B"
    STATUS_INFO = "#7FDBFF"
    STATUS_DANGER_BG = "rgba(255, 80, 80, 0.8)"
    STATUS_DANGER_BG_DARK = "#8B4A4A"  # 暗红（工具按钮用）
    STATUS_ARCHIVE_BG = "rgba(139, 92, 246, 0.8)"
    CARD_BG_DIM = "rgba(255, 255, 255, 0.04)"
    ARCHIVED_CARD_BG = "rgba(255, 180, 100, 0.08)"
    ARCHIVED_CARD_BORDER = "rgba(255, 150, 80, 0.2)"

    # ── 工具调用卡标题色（三态语义） ──────────────────
    # 折叠头标题（工具名/意图说明）的颜色，可经主题 YAML 同名小写键覆盖：
    # tool_title / tool_title_mcp / tool_title_subagent
    TOOL_TITLE = "#FFA500"  # 普通工具
    TOOL_TITLE_MCP = "#00BCD4"  # MCP 工具
    TOOL_TITLE_SUBAGENT = "#9C27B0"  # 子智能体任务

    # ── 语法高亮色 ────────────────────────────────────
    SYNTAX_STEP = "#4EC9B0"
    SYNTAX_TOOL = "#DCDCAA"
    SYNTAX_SUCCESS = "#6A9955"
    SYNTAX_ERROR = "#F14C4C"
    SYNTAX_RESULT = "#CE9178"

    # ── 标签色 ────────────────────────────────────────
    TAG_ACCENT = "#66c6ff"
    TAG_ACCENT_TEXT = "#aae0ff"
    TAG_PURPLE = "#b388ff"
    TAG_PURPLE_TEXT = "#d1b3ff"
    TAG_ORANGE = "#ffb366"
    TAG_ORANGE_TEXT = "#ffc999"
    TAG_GREEN = "#34d399"
    TAG_GREEN_TEXT = "#6ee7b7"

    # accent_warm 的 Colors 映射（主题已有该值，但 Colors 未暴露）
    ACCENT_WARM = "#f59e0b"

    # 语义色
    SUCCESS = "#22c55e"
    SUCCESS_DARK = "#3D7A5A"  # 暗绿（工具按钮用）
    WARNING = "#f59e0b"
    ERROR = "#ef4444"
    INFO = "#3b82f6"

    # 以下两个 attr 在 refresh() 中通过 theme.get() 设置，但类定义中缺少默认值
    CAPSULE_BG = "rgba(27, 35, 50, 180)"
    CAPSULE_BORDER = "rgba(43, 56, 80, 200)"

    # ── 颜色映射表 ──────────────────────────────────────
    # 约定：Colors 属性名 = YAML key 的 UPPER_CASE（下划线分割一致）
    # 以下列出非标准映射（YAML key → 不同的 Colors 属性名）。
    # 标准 1:1 映射由 refresh() 自动派生，无需在此声明。
    _COLOR_ALIASES = {
        "TEXT_ACCENT": "accent",  # YAML "accent" → Colors.TEXT_ACCENT
        "TAB_ACTIVE_BG": "selected_bg",  # YAML "selected_bg" → Colors.TAB_ACTIVE_BG
        "TAB_HOVER_BG": "hover_bg",  # YAML "hover_bg" → Colors.TAB_HOVER_BG
        "TEXT_SECONDARY_HOVER": "text_primary",  # YAML "text_primary" → Colors.TEXT_SECONDARY_HOVER
    }

    # Colors 属性名白名单 — 仅有这些属性经由主题 YAML 填充。
    # 不在白名单内的属性（如 SUCCESS, WARNING, TAB_INACTIVE 等）始终保持类级默认值。
    _THEME_SOURCED_ATTRS = None  # 懒加载，见 _get_theme_sourced_attrs()

    # 主题 YAML 中不作为颜色值的顶层 key（跳过）
    _SKIP_YAML_KEYS = frozenset({"name", "id", "window", "background", "input_glow_preset"})

    @classmethod
    def _get_theme_sourced_attrs(cls) -> frozenset:
        """获取所有应该由主题 YAML 填充的 Colors 属性名"""
        if cls._THEME_SOURCED_ATTRS is not None:
            return cls._THEME_SOURCED_ATTRS

        # 别名映射中的 attr
        aliased = set(cls._COLOR_ALIASES.keys())
        # 1:1 映射：从类属性中筛选出命名符合约定且不在跳过列表中的
        direct = set()
        for attr_name in dir(cls):
            if attr_name.startswith("_"):
                continue
            if attr_name.isupper() and attr_name not in aliased:
                yaml_key = attr_name.lower()
                if yaml_key not in cls._SKIP_YAML_KEYS:
                    direct.add(attr_name)
        # 排除非颜色值的类属性
        EXCLUDE = {"SUCCESS", "WARNING", "ERROR", "INFO", "TAB_INACTIVE"}
        cls._THEME_SOURCED_ATTRS = frozenset((direct | aliased) - EXCLUDE)
        return cls._THEME_SOURCED_ATTRS

    @classmethod
    def refresh(cls) -> None:
        """从 ThemeManager 同步当前主题颜色到类属性

        幂等缓存：同一份 theme dict 仅执行一次有效刷新，
        后续冗余调用（widget 初始化时普遍模式）直接跳过。
        """
        theme = current_theme()
        if not theme:
            return

        # 幂等检查：主题 dict 未变化时跳过刷新
        current_items = frozenset(theme.items())
        if cls._cached_theme_items == current_items:
            return
        cls._cached_theme_items = current_items

        # YAML 的可选项未声明时使用类定义的默认值，避免沿用上一个主题的覆盖值。
        for attr, default in _THEME_TOKEN_DEFAULTS.items():
            setattr(cls, attr, default)

        # 1. 特殊处理：CARD_BG 需要 {alpha} 模板
        if "card_bg" in theme:
            cls.CARD_BG = (
                theme["card_bg"].rsplit(",", 1)[0] + ", {alpha})"
                if theme["card_bg"].startswith("rgba(")
                else theme["card_bg"]
            )

        # 2. 1:1 映射：yaml_key → Colors.UPPER(yaml_key)
        sourced = cls._get_theme_sourced_attrs()
        for yaml_key, val in theme.items():
            if yaml_key in cls._SKIP_YAML_KEYS:
                continue
            if yaml_key == "card_bg":
                continue  # 已在上方处理
            attr = yaml_key.upper()
            if attr in sourced:
                setattr(cls, attr, val)

        # 3. 别名映射：yaml_key → 非标准 Colors 属性名
        for attr, yaml_key in cls._COLOR_ALIASES.items():
            if yaml_key in theme:
                setattr(cls, attr, theme[yaml_key])

        # 3.5 老主题缺 search_highlight 键的回退：按主题深浅模式选缺省高亮色
        # （深色 → 亮金黑底约 9:1；浅色 → 深金白底约 4.7:1）。判定复用
        # theme_manager.is_light_theme（mode 显式声明优先，缺省按 text_primary 亮度）。
        # 键语义与缺省规则见 docs/plugins/themes.md
        if "search_highlight" not in theme:
            from app.utils.theme_manager import theme_manager

        # 3.6 工具标题三色：主题缺键时按深浅模式回退（浅色深橙/深青、深色亮紫）。
        # 解析逻辑与 theme_refresh 注入 CSS 变量共用 resolve_tool_title_colors。
        from app.utils.theme_manager import theme_manager

        _tt = resolve_tool_title_colors(theme, theme_manager.is_light_theme())
        cls.TOOL_TITLE = _tt["tool_title"]
        cls.TOOL_TITLE_MCP = _tt["tool_title_mcp"]
        cls.TOOL_TITLE_SUBAGENT = _tt["tool_title_subagent"]
        # 4. 发光预设（最后执行，会覆盖已设置的单个发光 token）
        preset_name = theme.get("input_glow_preset")
        if preset_name:
            if not cls.apply_glow_preset(preset_name):
                import warnings

                warnings.warn(
                    f"[design_tokens] Unknown input_glow_preset: {preset_name!r} "
                    f"(valid: {sorted(GLOW_PRESETS.keys())}); falling back to class defaults."
                )

        # 5. 刷新全局 tooltip 样式（跟随主题）
        _apply_tooltip_style()

    @classmethod
    def apply_glow_preset(cls, preset_name: str) -> bool:
        """应用发光预设：**只覆盖发光强度 token，不覆盖 INPUT_FOCUS_BORDER**

        INPUT_FOCUS_BORDER（颜色）由主题 yaml 自己负责，预设不介入。
        这样主题可以自由组合"颜色 + 强度"，例如辐射绿 fallback + ember 强度。

        Args:
            preset_name: GLOW_PRESETS 的 key（subtle / breath / platinum / ember）

        Returns:
            True 应用成功；False 预设名无效（调用方应降级到类级默认值）
        """
        preset = GLOW_PRESETS.get(preset_name)
        if preset is None:
            return False
        cls.INPUT_GLOW_PRIMARY_ALPHA = preset.get("input_glow_primary_alpha", cls.INPUT_GLOW_PRIMARY_ALPHA)
        cls.INPUT_GLOW_PRIMARY_BLUR = preset.get("input_glow_primary_blur", cls.INPUT_GLOW_PRIMARY_BLUR)
        cls.INPUT_GLOW_AMBIENT_ALPHA = preset.get("input_glow_ambient_alpha", cls.INPUT_GLOW_AMBIENT_ALPHA)
        cls.INPUT_GLOW_AMBIENT_BLUR = preset.get("input_glow_ambient_blur", cls.INPUT_GLOW_AMBIENT_BLUR)
        cls.INPUT_GLOW_UNFOCUSED_AMBIENT_ALPHA = preset.get(
            "input_glow_unfocused_ambient_alpha",
            cls.INPUT_GLOW_UNFOCUSED_AMBIENT_ALPHA,
        )
        cls.INPUT_GLOW_UNFOCUSED_AMBIENT_BLUR = preset.get(
            "input_glow_unfocused_ambient_blur",
            cls.INPUT_GLOW_UNFOCUSED_AMBIENT_BLUR,
        )
        return True


_THEME_TOKEN_DEFAULTS = {attr: getattr(Colors, attr) for attr in Colors._get_theme_sourced_attrs()}

# 工具标题三色缺省（light, dark）：浅底亮橙/亮青对比度仅 1.5~2.0:1，
# 深底深紫仅 2.2~3.3:1；浅色换深橙/深青、深色换亮紫后全部 ≥ 4.5:1。
_TOOL_TITLE_DEFAULTS = {
    "tool_title": ("#9A3412", "#FFA500"),
    "tool_title_mcp": ("#155E75", "#00BCD4"),
    "tool_title_subagent": ("#9C27B0", "#C084FC"),
}


def resolve_tool_title_colors(theme: dict | None, is_light: bool) -> dict[str, str]:
    """工具标题三色（tool_title / tool_title_mcp / tool_title_subagent）的生效值。

    与 ``Colors.TOOL_TITLE*``、``theme_refresh._build_css_var_js`` 同源：
    主题 YAML 显式声明同名小写键时用主题值，缺键按深/浅模式取默认。
    """
    theme = theme or {}
    out = {}
    for key, (light_val, dark_val) in _TOOL_TITLE_DEFAULTS.items():
        val = theme.get(key)
        out[key] = val if isinstance(val, str) and val else (light_val if is_light else dark_val)
    return out


# Colors.refresh() 已延迟到首次调用时执行（ThemeManager 懒加载），
# 在 setup_ui 等入口点由显式 Colors.refresh() 调用触发。
# 移除模块级调用以加速 import 阶段。
# Colors 类默认值（暗色主题）在 theme 加载前即可安全使用。


# ============ 动效系统 ============
class Animations:
    """动画时间与缓动 Token — 克制使用，仅关键处动效

    ## 两套坐标：方向优先，量级兜底

    **首选方向语义**（ENTER/EXIT/HOVER/PRESS），它们编码了「进入慢一点让人看清、
    退出快一点不拖沓」的手感规则，是全项目唯一推荐用法。``FAST/NORMAL/SLOW``
    是早期量级式命名，仅为存量代码保留，新代码不要用。

    ## 时长阶梯（ms）

    | 场景 | Token | 值 |
    |---|---|---|
    | 按下/释放、极轻反馈 | ``PRESS_MS`` | 80 |
    | hover 进出、箭头旋转 | ``HOVER_MS`` | 120 |
    | 收起/退出/淡出 | ``EXIT_MS`` | 170 |
    | 通用过渡（兼容旧值） | ``NORMAL_MS`` | 200 |
    | 展开/进入/淡入 | ``ENTER_MS`` | 220 |
    | 大范围位移、重排 | ``SLOW_MS`` | 300 |
    """

    # ── 方向语义（新代码用这一组）──
    PRESS_MS = 80  # 按下/释放：几乎瞬时，只做状态确认
    HOVER_MS = 120  # hover 进出：要快，慢了显得钝、拖影
    EXIT_MS = 170  # 收起/退出/淡出：比进入短一档，避免拖沓
    ENTER_MS = 220  # 展开/进入/淡入：稍长，让眼睛跟上内容变化
    SLOW_MS = 300  # 大范围位移、整块重排

    # ── 量级语义（存量兼容，勿用于新代码）──
    FAST_MS = 150  # 按钮按下/释放
    NORMAL_MS = 200  # 卡片淡入、过渡
    EXPAND_MS = 180  # 展开/折叠（轴向 maximumHeight/Width 动画）

    # 缓动曲线（QEasingCurve.Type，用法：QEasingCurve(Animations.EASE_OUT)）
    EASE_OUT = QEasingCurve.OutCubic  # 默认：出场快、收尾稳

    # 方向语义配套（与 ENTER_MS/EXIT_MS 成对使用）
    EASE_ENTER = QEasingCurve.OutCubic  # 进入：起步快、收尾稳
    # 离场：**不能**用 OutCubic。轴向尺寸按 (1-t)^3 衰减时最后 12.5% 的距离
    # 要磨掉一半时间，观感是「收到一半顿一下才收完」（工作台面板实测同款成因）。
    # OutQuad 把尾段压到 25% 距离磨一半时间，收尾利落。
    EASE_EXIT = QEasingCurve.OutQuad

    EASE_IN = QEasingCurve.InCubic  # 内部使用：起步慢、加速离场
    EASE_IN_OUT = QEasingCurve.InOutQuad  # 对称位移

    # hover 专用：InOutQuad 两头慢，手指快速划过多个按钮时明显发钝，
    # 改 OutQuad 起步即到、收尾放缓，手感轻快。
    EASE_HOVER = QEasingCurve.OutQuad
    # 轻微回弹（弹入/强调），幅度不可控，慎用于布局类动画
    EASE_OVERSHOOT = QEasingCurve.OutBack

    # 位移量
    FADE_SLIDE_Y = 8  # 淡入上滑像素数

    # 「减少动态效果」检测结果缓存（None = 未检测）
    _reduce_motion: bool | None = None

    @classmethod
    def motion_enabled(cls) -> bool:
        """系统未开启「减少动态效果」时返回 True。

        应用内「始终播放动效」（外观页）为真时无条件返回 True：系统级辅助
        功能偏好常被优化工具/精简镜像改成关闭，用户看不到任何过渡动画时
        需要一个显式逃生口。

        消费方约定：返回 False 时跳过动画、直接把属性置为终值
        （保留状态反馈，去掉运动过程）。系统检测结果进程内缓存一次。
        """
        if cls._motion_override():
            return True
        if cls._reduce_motion is None:
            cls._reduce_motion = cls._detect_reduce_motion()
        return not cls._reduce_motion

    @staticmethod
    def _motion_override() -> bool:
        """读外观设置「始终播放动效」；配置层不可用时按未开启处理"""
        try:
            from app.utils.config import Settings

            instance = Settings._instance  # 不触发懒初始化（无配置即无覆盖）
            if instance is None:
                return False
            return bool(instance.ui_motion_always_on.value)
        except Exception:
            return False

    @classmethod
    def refresh_reduce_motion(cls) -> None:
        """丢弃系统偏好探测缓存（系统开关在运行期被改动后重新探测）"""
        cls._reduce_motion = None

    @staticmethod
    def _detect_reduce_motion() -> bool:
        """读取系统动画偏好；Windows/macOS 实现，其他平台视为开启动画。"""
        if sys.platform == "win32":
            try:
                # SPI_GETCLIENTAREAANIMATION = 0x1042：pvParam 收 BOOL。Win32 的
                # BOOL 是 4 字节 int，用 c_bool（1 字节）会被越界写 3 字节。
                # 返回 0 = 查询失败，按「开启动画」处理。
                v = ctypes.c_int(0)
                ok = ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(v), 0)
                if not ok:
                    return False
                return v.value == 0
            except Exception:
                return False
        if sys.platform == "darwin":
            try:
                # macOS「减少动态效果」辅助功能偏好。AppKit（pyobjc）缺失
                # 或查询失败按「开启动画」处理（与旧 Windows 失败分支同口径）。
                from AppKit import NSWorkspace

                return bool(NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceMotion())
            except Exception:
                return False
        return False


# ============ 阴影系统 ============
class Shadows:
    """阴影 Token — 通过 QGraphicsDropShadowEffect 实现"""

    # 标准卡片阴影
    CARD = {
        "blur_radius": 12,
        "offset_x": 0,
        "offset_y": 4,
        "color": "rgba(0, 0, 0, 0.25)",
    }
    # 浮动卡片阴影（更明显）
    FLOATING = {
        "blur_radius": 20,
        "offset_x": 0,
        "offset_y": 8,
        "color": "rgba(0, 0, 0, 0.35)",
    }
    # ===== 聚焦发光（halo cascade — 主光 + 环境光晕双层 token）=====
    # 焦点态时输入卡 + 工具栏一起发光，构成"发光胶囊"。
    # 两者同色系（取自 Colors.INPUT_FOCUS_BORDER，主题感知），
    # 通过 alpha / blur 的差异营造"主光 → 回声"的层次：
    # 上紧下散、上亮下柔，不抢戏也不脱节。
    #
    # 注意：GLOW_* 系列不携带 color 字段 — 颜色由调用方从
    # Colors.INPUT_FOCUS_BORDER 读取，alpha 由 token 显式声明。
    # 这样主题切换时颜色自动跟随，无需维护两套 rgba 字面量。

    # 聚焦主光源 — 输入卡等"活动"控件的辉光
    # alpha 较高、blur 紧凑 → 收紧、聚焦，是胶囊的"光源"
    GLOW_PRIMARY = {
        "blur_radius": 26,
        "offset_x": 0,
        "offset_y": 0,
        "alpha": 195,
    }
    # 聚焦环境光晕 — 工具栏等"次级"控件的余光
    # alpha 较主光源低 ~44%、blur 较主光源宽 ~38%
    # → 弥散、柔和，像主光"洒"过来的余晖
    GLOW_AMBIENT = {
        "blur_radius": 36,
        "offset_x": 0,
        "offset_y": 0,
        "alpha": 110,
    }
    # 兼容旧名（历史别名，等价于 GLOW_PRIMARY）
    GLOW = GLOW_PRIMARY

    # 输入卡双层 halo 专用
    INPUT_GLOW_PRIMARY = {
        "blur_radius": 18,
        "offset_x": 0,
        "offset_y": 0,
        "alpha": 220,
    }
    INPUT_GLOW_AMBIENT = {
        "blur_radius": 42,
        "offset_x": 0,
        "offset_y": 0,
        "alpha": 80,
    }


# ============ 圆角系统 ============
# 全项目唯一的圆角定义（此前存在两份同名的 BorderRadius 类，后者静默覆盖前者，
# 属于历史重复；现合并为一处，避免"改了没生效"的陷阱）。
#
# 统一节奏：4 / 6 / 10 / 14 / 18 —— 相邻档位比值接近 1.5，视觉层级可辨且不跳。
# 旧代码的圆角值散落在 3/4/5/6/8/9/10/18/999 之间，缺乏节奏感，正逐步收敛到本表。
class BorderRadius:
    """圆角 Token"""

    XS = "4px"  # 徽章、小标签、滚动条
    SM = "6px"  # 按钮、行内代码、工具块
    MD = "10px"  # 卡片、代码块、表格（主力档位）
    LG = "14px"  # 大容器、浮层
    XL = "18px"  # 搜索框、输入区域
    PILL = "999px"  # 胶囊/全圆角

    # 向后兼容别名（历史代码大量使用，保留原名避免破坏性改动）
    # 注意：MD 由 8px 调整为 10px 是刻意的——8 与 SM(6) 太接近，层级不明显。
    CARD = MD
    INPUT = XL

    # CSS 变量声明串：供 QWebEngine 正文样式注入，保证 Web 侧与 Qt 侧同源。
    # 用法：在 :root 中插入 BORDER_RADIUS_CSS_VARS，正文 CSS 用 var(--r-md) 引用。
    CSS_VARS = "--r-xs: 4px; --r-sm: 6px; --r-md: 10px; --r-lg: 14px; --r-xl: 18px; --r-pill: 999px;"


# ============ 间距系统 ============


# ============ 字体系统 ============




# ============ 组件尺寸 ============
class Sizes:
    """组件尺寸 Token"""

    ICON_SM = QSize(12, 12)
    ICON_MD = QSize(16, 16)
    ICON_LG = QSize(20, 20)

    BUTTON_H_SM = 29  # 小按钮高度
    BUTTON_H_MD = 36  # 中按钮高度

    CARD_MIN_H = 53  # 列表项最小高度

    # ToolButton 统一规格
    TOOL_BUTTON_SZ = QSize(28, 28)
    TOOL_ICON_SZ = QSize(14, 14)

    # SwitchButton 统一规格
    SWITCH_WIDTH = 50


# ============ CSS 模板 ============
class CardStyles:
    """卡片样式模板"""

    @staticmethod
    def card(alpha: int = 250) -> str:
        """标准卡片样式"""
        Colors.refresh()
        return f"""
            CardWidget, SimpleCardWidget {{
                background-color: {Colors.CARD_BG.format(alpha=alpha)};
                border: 1px solid {Colors.BORDER};
                border-radius: {BorderRadius.MD};
            }}
        """

    # 浮层卡表面圆角（与 SystemCardFrame / QueueMessageCard / UndoDeleteCard 同族）
    FLOATING_RADIUS = 10

    @staticmethod
    def floating(cls_name: str, alpha: int = 250, border: str | None = None) -> str:
        """浮层卡表面规范单一真源：CARD_BG 底 + 中性边框 + 四角同圆角。

        底部/顶部悬浮卡（子智能体、命令、文件提及、问题、排队、撤销）与系统卡
        框架共用本函数，避免各卡各写一套导致主题漂移。

        Args:
            cls_name: QSS 类型选择器名，必须与 widget 类名逐字一致。
            alpha: 底色不透明度；250 而非 255，留一点透底让边缘过渡自然。
            border: 边框色，默认主题中性 BORDER。需要状态语义时才传饱和色。

        ⚠️ 配套要求：调用方必须 setAttribute(Qt.WA_StyledBackground, True)。
        自定义 QWidget 子类不设该属性时，QSS 的 background / border /
        border-radius 一行都不会绘制（QLabel 例外，它天然绘制背景）。
        2026-09-14 排查「子智能体/命令/文件卡没有容器」时实测：全项目 13 处
        自绘表面只有排队卡、撤销卡配对了该属性，其余全部静默失效——样式写了
        等于没写，卡片内容直接裸浮在对话区上。
        """
        Colors.refresh()
        return (
            f"{cls_name} {{"
            f" background-color: {Colors.CARD_BG.format(alpha=alpha)};"
            f" border: 1px solid {border or Colors.BORDER};"
            f" border-radius: {CardStyles.FLOATING_RADIUS}px;"
            f" }}"
        )


    @staticmethod
    def scroll_area() -> str:
        """滚动区域样式 — 超薄、半透明、精致"""
        Colors.refresh()
        return f"""
            QScrollArea {{
                border: none;
                background: transparent;
            }}
            QScrollArea > QWidget > QWidget {{
                background: transparent;
            }}
            QScrollBar:vertical {{
                background: transparent;
                width: 6px;
                margin: 0;
            }}
            QScrollBar::handle:vertical {{
                background: {Colors.SCROLLBAR_HANDLE_BG};
                border-radius: {BorderRadius.XS};
                min-height: 30px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: {Colors.SCROLLBAR_HANDLE_HOVER_BG};
                width: 8px;
            }}
            QScrollBar::handle:vertical:pressed {{
                background: {Colors.SCROLLBAR_HANDLE_HOVER_BG};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0;
            }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: none;
            }}
        """

    @staticmethod
    def edit_card_style() -> str:
        """统一表单输入框样式（供 mcp/hook/provider_edit/gateway 等设置卡片复用）"""
        Colors.refresh()
        from app.utils.design_tokens import font_size_css

        return f"""
        QWidget {{
            background: transparent;
        }}
        QLineEdit {{
            background-color: {Colors.CONTENT_BG};
            color: {Colors.TEXT_PRIMARY};
            border: 1px solid {Colors.BORDER};
            border-radius: {BorderRadius.XS};
            padding: 4px 8px;
            {_get_font_family_css()}
            {font_size_css(12)}
        }}
        QLineEdit:focus {{
            border-color: {Colors.INPUT_FOCUS_BORDER};
        }}
        QLineEdit::placeholder {{
            color: {Colors.INPUT_PLACEHOLDER};
        }}
        QPlainTextEdit {{
            background-color: {Colors.CONTENT_BG};
            color: {Colors.TEXT_PRIMARY};
            border: 1px solid {Colors.BORDER};
            border-radius: {BorderRadius.XS};
            padding: 4px 8px;
            {_get_font_family_css()}
            {font_size_css(12)}
        }}
        QPlainTextEdit:focus {{
            border-color: {Colors.INPUT_FOCUS_BORDER};
        }}
        """


    @staticmethod
    def title_label() -> str:
        """标题文字样式"""
        Colors.refresh()
        return f"color: {Colors.TEXT_ACCENT};"



class TabStyles:
    """标签样式模板"""

    @staticmethod
    def active() -> str:
        Colors.refresh()
        return f"""
            QLabel {{
                color: {Colors.TEXT_PRIMARY};
                {font_size_css(11)}
                font-weight: bold;
                padding: 3px 8px;
                border-radius: {BorderRadius.XS};
                background-color: {Colors.TAB_ACTIVE_BG};
                font-family: '{_get_global_font()}';
            }}
        """

    @staticmethod
    def inactive() -> str:
        Colors.refresh()
        return f"""
            QLabel {{
                color: {Colors.TEXT_SECONDARY};
                {font_size_css(11)}
                padding: 3px 8px;
                border-radius: {BorderRadius.XS};
                cursor: pointer;
                font-family: '{_get_global_font()}';
            }}
            QLabel:hover {{
                color: {Colors.TEXT_PRIMARY};
                background-color: {Colors.TAB_HOVER_BG};
            }}
        """




class ButtonStyles:
    """按钮统一样式模板"""

    @staticmethod
    def tool_button() -> str:
        """ToolButton 透明背景样式"""
        return f"background-color: transparent; border-radius: {BorderRadius.XS};"

    @staticmethod
    def primary_action() -> str:
        """主操作按钮样式（用于 ManualUpdateCard 等）"""
        return f"""
            PrimaryPushButton {{
                background-color: #0078d4;
                color: #ffffff;
                border: none;
                border-radius: {BorderRadius.SM};
                padding: 5px 16px;
                {font_size_css(13)}
                font-weight: bold;
            }}
            PrimaryPushButton:hover {{
                background-color: {Colors.BORDER_ACCENT};
            }}
            PrimaryPushButton:pressed {{
                background-color: {Colors.SELECTED_BG};
            }}
            PrimaryPushButton:disabled {{
                background-color: #444;
                color: #888;
            }}
        """


class SwitchStyles:
    """开关统一样式模板"""

    @staticmethod
    def configure(switch) -> None:
        """统一配置 SwitchButton：无文字标签 + 固定宽度"""
        switch.setOnText("")
        switch.setOffText("")
        switch.setFixedWidth(Sizes.SWITCH_WIDTH)


class ComboBoxStyles:
    """下拉框统一样式模板"""

    @staticmethod
    def dark_combo() -> str:
        """深色主题下拉框样式"""
        return f"""
            QComboBox {{
                color: {Colors.TEXT_PRIMARY};
                background-color: {Colors.CONTENT_BG};
                border: 1px solid {Colors.BORDER};
                border-radius: {BorderRadius.SM};
                padding: 5px 12px 5px 10px;
                min-height: 28px;
                {font_size_css(12)}
            }}
            QComboBox:hover {{
                border: 1px solid {Colors.TEXT_ACCENT};
                background-color: {Colors.HOVER_BG};
            }}
            QComboBox:focus {{
                border: 1px solid {Colors.TEXT_ACCENT};
            }}
            QComboBox::drop-down {{
                border: none;
                width: 20px;
                subcontrol-origin: padding;
                subcontrol-position: right center;
            }}
            QComboBox::down-arrow {{
                image: none;
                border-left: 5px solid transparent;
                border-right: 5px solid transparent;
                border-top: 5px solid #888888;
                width: 0px;
                height: 0px;
                margin-right: 4px;
            }}
            QComboBox::down-arrow:hover {{
                border-top-color: {Colors.TEXT_ACCENT};
            }}
        """

    @staticmethod
    def dark_combo_dropdown() -> str:
        """深色主题下拉框弹出列表样式"""
        # 选中项：TEXT_ACCENT 实心底，前景按底亮度自适应（真黑主题 accent 是纯白）
        selected_fg = readable_text_on(Colors.TEXT_ACCENT)
        return f"""
            QAbstractItemView {{
                color: {Colors.TEXT_PRIMARY};
                background-color: {Colors.CONTENT_BG};
                border: 1px solid {Colors.BORDER};
                border-radius: {BorderRadius.SM};
                padding: 4px;
                outline: none;
                show-decoration-selected: 1;
            }}
            QAbstractItemView::item {{
                padding: 6px 14px 6px 12px;
                min-height: 36px;
                border-radius: {BorderRadius.XS};
            }}
            QAbstractItemView::item:hover {{
                background-color: {Colors.HOVER_BG};
            }}
            QAbstractItemView::item:selected {{
                background-color: {Colors.TEXT_ACCENT};
                color: {selected_fg};
            }}
            QScrollBar:vertical {{
                background: {Colors.CONTENT_BG};
                border: none;
                width: 14px;
                margin: 4px 2px 4px 2px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: none;
            }}
        """

    @staticmethod
    def apply(combo_box, include_dropdown: bool = True) -> None:
        """一站式下拉框样式应用（统一入口）

        自动挂载主题感知样式 + 下拉列表样式，避免各组件重复实现。
        Args:
            combo_box: 目标 QComboBox 控件
            include_dropdown: 是否同时设置弹出列表样式（默认 True）
        """
        Colors.refresh()
        combo_box.setStyleSheet(ComboBoxStyles.dark_combo())
        if include_dropdown and hasattr(combo_box, "view") and combo_box.view() is not None:
            combo_box.view().setStyleSheet(ComboBoxStyles.dark_combo_dropdown())


# ============ 便捷函数 ============




def get_icon_button_style(radius: int = 6) -> str:
    """图标按钮统一样式：透明底 + 主题 hover 圆角块
    标题栏「切换页面」与侧栏「新建对话」行尾三点共用，避免两处各写一份
    QSS 后颜色/圆角漂移。
    """
    Colors.refresh()
    return f"""
        QPushButton {{
            background: transparent;
            border: none;
            border-radius: {int(radius)}px;
            padding: 0;
            outline: none;
        }}
        QPushButton:hover {{
            background: {Colors.TAB_HOVER_BG};
        }}
    """


def get_sidebar_badge_style(
    tone: str = "muted",
    *,
    dot: bool = False,
    color: str = "",
    bg: str = "",
    radius: int = 8,
    font_px: int = 10,
    bold: bool = False,
) -> str:
    """侧栏 / 标题栏行尾胶囊样式（唯一来源）

    tone 预设色：muted（灰，默认）/ accent / success / warning / danger。
    color / bg 直接覆盖 tone（空 = 用 tone）。dot=True 时渲染成小圆点：
    无文字、定宽定高、圆角收成 50%，由调用方设 fixedSize。
    """
    Colors.refresh()
    tone_bg = {
        "muted": Colors.HOVER_BG,
        "accent": Colors.TEXT_ACCENT,
        "success": Colors.SUCCESS,
        "warning": Colors.WARNING,
        "danger": Colors.ERROR,
    }
    background = bg or tone_bg.get(tone, Colors.HOVER_BG)
    if color:
        fg = color
    elif tone == "muted":
        fg = Colors.TEXT_MUTED
    else:
        # 实心底 + 文字：按底色亮度选前景（主题 accent 可能是纯白）
        fg = readable_text_on(background, Colors.BUTTON_TEXT_ON_ACCENT)
    weight = " font-weight: 600;" if bold else ""
    if dot:
        return f"QLabel {{ background: {background}; border-radius: {int(radius)}px; border: none; }}"
    return (
        f"QLabel {{ color: {fg}; background: {background};"
        f" border-radius: {int(radius)}px; padding: 1px 7px; min-width: 14px;"
        f" {_get_font_family_css()} font-size: {int(font_px)}px;{weight} }}"
    )


def get_popup_menu_container_style(min_width: int = 0) -> str:
    """弹窗菜单容器样式：10px 圆角 + 实底卡片 + 1px 边框

    只含 QMenu 块。自绘行（QWidgetAction）的菜单只能用这一层：一旦再叠加
    QMenu::item padding 或 QSS min-width，QMenu 的窗口宽度会和 action 行宽度
    脱钩，选中行底色填不满。
    Args:
        min_width: 菜单最小宽度（px），0 表示不限制。
    """
    Colors.refresh()
    width_css = f"min-width: {int(min_width)}px;" if min_width else ""
    return f"""
        QMenu {{
            background: {Colors.CARD_BG.format(alpha=255)};
            border: 1px solid {Colors.BORDER};
            border-radius: 10px;
            padding: 5px;
            {width_css}
        }}
    """


def get_popup_menu_style(min_width: int = 0) -> str:
    """动作菜单（QAction）统一样式：容器 + 行高亮 + 分隔线

    左 padding 24 留出 checkable 项的对勾列。
    Args:
        min_width: 菜单最小宽度（px），0 表示不限制。
    """
    return get_popup_menu_container_style(min_width) + f"""
        QMenu::item {{
            padding: 7px 14px 7px 24px;
            border-radius: 6px;
            color: {Colors.TEXT_PRIMARY};
            {font_size_css(13)}
        }}
        QMenu::item:selected {{
            background: {Colors.TAB_HOVER_BG};
        }}
        QMenu::item:disabled {{
            color: {Colors.TEXT_MUTED};
        }}
        QMenu::separator {{
            height: 1px;
            background: {Colors.BORDER};
            margin: 4px 8px;
        }}
    """


def get_unified_scrollbar_style(width: int = 6) -> str:
    """全局统一的滚动条样式 — 现代简约、薄而精致、主题感知

    供各 widget 复用，消除 12+ 处的重复定义。
    Args:
        width: 滚动条宽度（像素），默认 6，有效范围 4-20。
    """
    # 限制宽度范围，防止异常输入产生退化样式
    width = max(4, min(int(width), 20))
    Colors.refresh()
    return f"""
        QScrollBar:vertical {{
            background: transparent;
            width: {width}px;
            margin: 0;
        }}
        QScrollBar::handle:vertical {{
            background: {Colors.SCROLLBAR_HANDLE_BG};
            border-radius: {width // 2}px;
            min-height: 30px;
        }}
        QScrollBar::handle:vertical:hover {{
            background: {Colors.SCROLLBAR_HANDLE_HOVER_BG};
            width: {width + 2}px;
        }}
        QScrollBar::handle:vertical:pressed {{
            background: {Colors.SCROLLBAR_HANDLE_HOVER_BG};
        }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
            height: 0;
        }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
            background: none;
        }}
        QScrollBar:horizontal {{
            background: transparent;
            height: {width}px;
            margin: 0;
        }}
        QScrollBar::handle:horizontal {{
            background: {Colors.SCROLLBAR_HANDLE_BG};
            border-radius: {width // 2}px;
            min-width: 30px;
        }}
        QScrollBar::handle:horizontal:hover {{
            background: {Colors.SCROLLBAR_HANDLE_HOVER_BG};
            height: {width + 2}px;
        }}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
            width: 0;
        }}
        QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
            background: none;
        }}
    """




class _EntryFade(QPropertyAnimation):
    """让 Qt 管理完成回调的生命周期，避免闭包跨卡片回收持有 widget。"""

    @pyqtSlot()
    def drop_effect(self) -> None:
        widget = self.parent()
        if widget is None or getattr(widget, "_fade_anim", None) is not self:
            return
        # 动画结束立即摘除 effect：带 effect 的 widget 走 Qt 离屏合成路径，
        # macOS 上后台标签页期间积累的绘制欠账在重新可见时不被补画
        # （表现为气泡底色缺失、露出场景背景图，resize 才恢复）。
        # 摘除后卡片回到常规绘制路径，也消除「父级常驻 effect + 子级 effect
        # 合成不可靠」这一历史坑的前提（2026-09-16「先显示随后消失」同因）。
        widget._fade_anim = None
        if widget.graphicsEffect() is self.targetObject():
            widget.setGraphicsEffect(None)
        self.deleteLater()


def fade_in_widget(widget, duration: int = Animations.NORMAL_MS):
    """为 widget 添加淡入动画（透明度 0→1），简洁克制"""
    if not Animations.motion_enabled():
        return  # reduced-motion：跳过淡入（控件默认 opacity 即 1）
    from PyQt5.QtWidgets import QGraphicsOpacityEffect

    effect = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(effect)
    anim = _EntryFade(effect, b"opacity", widget)
    anim.setDuration(duration)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)

    widget._fade_anim = anim
    anim.finished.connect(anim.drop_effect)
    anim.start()




# ── 全局 tooltip 样式（跟随主题） ──────────────────────


def _rgba_to_qcolor(value: str) -> "QColor":
    """将 rgba(r,g,b,a) / rgb(r,g,b) / #rrggbb 字符串转为 QColor。

    QColor 构造函数不认 CSS rgba()/rgb() 写法，主题 YAML 中大量使用
    rgba(r,g,b,a)，直接丢给 QColor 会退化为黑色。此处手动解析。
    """
    from PyQt5.QtGui import QColor

    s = str(value or "").strip()
    try:
        if s.startswith("#"):
            return QColor(s)
        elif s.lower().startswith(("rgba(", "rgb(")):
            inner = s[s.index("(") + 1 : s.rindex(")")]
            parts = [p.strip() for p in inner.split(",")]
            if len(parts) >= 3:
                r, g, b = (int(round(float(parts[i]))) for i in range(3))
                a = 255
                if len(parts) >= 4:
                    av = float(parts[3])
                    a = int(round(av * 255)) if av <= 1 else int(round(av))
                return QColor(
                    max(0, min(255, r)),
                    max(0, min(255, g)),
                    max(0, min(255, b)),
                    max(0, min(255, a)),
                )
        return QColor(s)
    except Exception:
        return QColor(33, 33, 38, 246)


#: 公开别名 —— 主题色值（主题 YAML 里大量使用 rgba(r,g,b,a)）转 QColor 的唯一入口。
#: 新代码请用这个名字，不要自己写解析，也不要直接 ``QColor(Colors.X)``
#: （对 rgba() 会得到一个 invalid 的 QColor，渲染时表现为颜色不生效）。
qcolor_from_token = _rgba_to_qcolor


# ── 实心强调色底上的前景文字（可读性保障） ──────────────
#: 底色过亮时的深色前景候选。
#: 不拿 Colors.BUTTON_TEXT_ON_ACCENT 兜底：该 token 可被主题设成纯白
#: （true-black / amoled-black），当深色候选用会再次落到「白底白字」。
_ON_COLOR_DARK = "#1A1F2B"
_ON_COLOR_LIGHT = "#FFFFFF"


def _srgb_luminance(color: "QColor") -> float:
    """WCAG 2.1 相对亮度：sRGB 分量线性化后按 0.2126/0.7152/0.0722 加权。"""

    def _lin(v: int) -> float:
        v /= 255.0
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(color.red()) + 0.7152 * _lin(color.green()) + 0.0722 * _lin(color.blue())


def _contrast_ratio(fg: "QColor", bg: "QColor") -> float:
    """WCAG 对比度，取值 1（同色）~ 21（纯黑对纯白）。"""
    l1, l2 = _srgb_luminance(fg), _srgb_luminance(bg)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def readable_text_on(bg_spec: str, preferred: str | None = None, min_ratio: float = 3.0) -> str:
    """按底色实际亮度选前景文字色，用于「主题色实心底 + 文字」的按钮/选中项。

    主题的 accent / realtime_accent 可能是纯白（true-black、amoled-black、
    slinky-grey 等），此时硬编码的 ``color: #ffffff`` 会变成白底白字、
    完全不可见（2026-11-02 真黑主题提问卡「提交」按钮实锤）。

    判定用 WCAG 对比度而不是「亮度大于 0.5 就用黑字」的拍脑袋阈值：
    主题自带的前景色对比度达标就沿用（保留主题性格），不达标才在
    深色 / 白色之间取对比度更高者。半透明底按 RGB 直接比较（alpha 忽略），
    按钮底色 alpha 普遍为 255，误差可忽略。

    Args:
        bg_spec: 底色，支持 ``#rrggbb`` 与主题 YAML 常用的 ``rgba()`` / ``rgb()``。
        preferred: 优先采用的前景色（通常是 Colors.BUTTON_TEXT_ON_ACCENT）。
        min_ratio: 可读下限。按钮字号偏小但加粗，按 WCAG AA 大字标准取 3.0。

    Returns:
        ``#rrggbb`` 前景色；底色解析失败时返回 preferred 或白色。
    """
    from PyQt5.QtGui import QColor

    bg = _rgba_to_qcolor(bg_spec) if bg_spec else None
    if bg is None or not bg.isValid():
        return preferred or _ON_COLOR_LIGHT

    if preferred:
        pref = _rgba_to_qcolor(preferred)
        if pref.isValid() and _contrast_ratio(pref, bg) >= min_ratio:
            return preferred

    # 白色优先：深色底配白字是全项目按钮的默认设计语言，主题把底色设成深色
    # 就是为配白字（azure #3b82f6 白字 3.68 已达标），不要因为深色字对比度
    # 略高就反转，那会把深蓝底染成脏灰。只有白字确实看不清时才反转。
    dark, light = QColor(_ON_COLOR_DARK), QColor(_ON_COLOR_LIGHT)
    if _contrast_ratio(light, bg) >= min_ratio:
        return _ON_COLOR_LIGHT
    if _contrast_ratio(dark, bg) >= min_ratio:
        return _ON_COLOR_DARK
    # 两头都不达标（中间灰调）→ 取对比度更高者，总比继续用原色强
    return _ON_COLOR_DARK if _contrast_ratio(dark, bg) >= _contrast_ratio(light, bg) else _ON_COLOR_LIGHT


# 模块级状态：供 monkey-patched qfluentwidgets ToolTip.showEvent 读取当前主题色
_tooltip_theme: dict = {}
_tooltip_qf_patched: bool = False


def _apply_tooltip_style() -> None:
    """用当前主题色设置全局 tooltip 样式

    统一规范：
    - 背景：主题 card_bg_solid（实底卡片色，亮/暗自适应）
    - 文字：主题 text_primary，字体 12px，字体家族跟随全局设置
    - 边框：主题 divider_color 细线 + 6px 圆角，悬浮感克制
    - 内边距：4px 8px，文字不贴边

    覆盖两种 tooltip 系统：
    1) 原生 QToolTip（widget.setToolTip() → 无 ToolTipFilter）
       → QToolTip.setPalette() 设色 + QToolTip.setFont() 设字体。
         故意不设 qapp.setStyleSheet()：stylesheet 会将 Qt 拖入 "stylesheet mode"，
         导致 palette 被 QStyleSheetStyle 忽略，亮/暗主题下颜色错乱。
    2) qfluentwidgets 自定义 ToolTip（经 ToolTipFilter → ToolTip widget）
       → monkey-patch ToolTip.showEvent，每次显示前用 self.setStyleSheet()
         完全替换 FluentStyleSheet.TOOL_TIP

    以下特殊 tooltip 不受此全局样式影响（各自独立绘制）：
    - ContextBreakdownTooltip（上下文占比条）
    - CodingPlanTooltip（套餐用量）
    - 命令卡片悬浮描述气泡（_DescTooltipBubble）
    """
    try:
        from PyQt5.QtWidgets import QApplication

        qapp = QApplication.instance()
        if qapp is None:
            return
    except Exception:
        return

    try:
        from loguru import logger as _log

        theme = current_theme()
        bg = theme.get("card_bg_solid", "rgba(30, 30, 32, 240)")
        tc = theme.get("text_primary", "#ffffff")
        border_c = theme.get("divider_color", "rgba(128,128,128,0.15)")
        ff = _get_global_font()
        fs = scale_font_size(11)

        _log.debug(f"[tooltip] apply: bg={bg[:40]} tc={tc} fs={fs} ff={ff}")

        # ── 1) 更新模块级主题字典（供 monkey-patch 读取） ──
        global _tooltip_theme
        _tooltip_theme = {
            "bg": bg,
            "tc": tc,
            "border_c": border_c,
            "ff": ff,
            "fs": fs,
        }

        # ── 2) 原生 QToolTip —— 用主题色样式化（备选兜底）──
        # 此处用主题色配置 QToolTip palette 和 font，
        # 确保直接调用 QToolTip.showText() 的组件（如图表）显示正确主题色，
        # 也作为任何未安装自绘 tooltip 的 widget 的兜底样式。
        from PyQt5.QtWidgets import QToolTip as _QToolTip
        from PyQt5.QtGui import QPalette as _QPalette, QFont as _QFont

        _pal = _QPalette()
        _pal.setColor(_QPalette.ToolTipBase, _rgba_to_qcolor(bg))
        _pal.setColor(_QPalette.ToolTipText, _rgba_to_qcolor(tc))
        _QToolTip.setPalette(_pal)
        _QToolTip.setFont(_QFont(ff, fs))

        # ── 3) qfluentwidgets ToolTip：monkey-patch showEvent ──
        _ensure_qfluentwidgets_tooltip_patch()
    except Exception:
        pass


def _ensure_qfluentwidgets_tooltip_patch() -> None:
    """对 qfluentwidgets ToolTip.showEvent 做一次性 monkey-patch。

    qfluentwidgets 的 ToolTip 在 __init__ 中通过 FluentStyleSheet.TOOL_TIP.apply()
    给自己设置了 widget 级样式表（ToolTip / ToolTip>#container / QLabel），
    导致 qapp.setStyleSheet() 对它无效。

    此处 monkey-patch showEvent，每次显示前直接替换 ToolTip 自身的整个样式表
    （self.setStyleSheet），用 DriFox 主题色覆盖 FluentStyleSheet 的默认值。
    样式结构保持与 FluentStyleSheet 一致（ToolTip / ToolTip>#container / QLabel），
    仅颜色/字号/圆角替换为主题感知值。
    """
    global _tooltip_qf_patched
    if _tooltip_qf_patched:
        return
    _tooltip_qf_patched = True

    try:
        from qfluentwidgets.components.widgets.tool_tip import ToolTip

        _original_show = ToolTip.showEvent

        def _patched_show_event(self, event):
            tt = _tooltip_theme  # 模块级 dict，主题切换时由 _apply_tooltip_style 更新
            if tt:
                # 完全替换 ToolTip 的样式表（覆盖 FluentStyleSheet.TOOL_TIP）
                self.setStyleSheet(f"""
                    ToolTip {{ border-radius: {BorderRadius.SM}; }}
                    ToolTip>#container {{
                        background-color: {tt["bg"]};
                        border: 1px solid {tt["border_c"]};
                        border-radius: {BorderRadius.SM};
                    }}
                    ToolTip>#container[transparent=true] {{
                        background-color: transparent;
                    }}
                    QLabel {{
                        color: {tt["tc"]};
                        background-color: transparent;
                        font-size: {tt["fs"]}px;
                        font-family: '{tt["ff"]}';
                        border: none;
                    }}
                """)
            _original_show(self, event)

        ToolTip.showEvent = _patched_show_event
    except Exception:
        pass


# 从 utils 导入字体家族 CSS 函数供复用


# ── 滚动性能：不透明内容层底色 ──────────────────────────


def opaque_surface_color(fg: str, alpha: int, backdrop: str) -> "QColor":
    """把「半透明前景叠在背景上」预合成成等价的不透明 QColor。

    用途：QScrollArea 的滚动位块传输（blit）优化要求内容 widget 自身不透明，
    否则 Qt 无法判断搬移后残留像素是否需与下层合成，会退化成全视口重绘
    （实测 200 行列表：透明 30 次 paint/滚动步 → 实底 4 次）。

    但多数滚动内容层下面垫的是**半透明面板**（如 #chatFrame 的
    ``CARD_BG alpha=150``），直接刷成 CARD_BG 实色会改变观感。本函数按
    source-over 预合成出视觉等价的实色，使「改实底」成为零视觉变更。

    公式（source-over，前景不透明度 a）：
        out = fg * a + backdrop * (1 - a)

    Args:
        fg: 前景色串（#rrggbb 或 rgba(r,g,b,a)），含 alpha 时以 alpha 参数为准。
        alpha: 前景不透明度 0-255。
        backdrop: 背景色串，必须是下层实际呈现的颜色。

    Returns:
        alpha 恒为 255 的 QColor；解析失败时回退中灰。
    """
    from PyQt5.QtGui import QColor

    f = _rgba_to_qcolor(fg)
    b = _rgba_to_qcolor(backdrop)
    if not f.isValid() or not b.isValid():
        return QColor("#2a2a2e")
    a = max(0.0, min(1.0, alpha / 255.0))
    r = int(round(f.red() * a + b.red() * (1 - a)))
    g = int(round(f.green() * a + b.green() * (1 - a)))
    bl = int(round(f.blue() * a + b.blue() * (1 - a)))
    return QColor(r, g, bl, 255)


def card_container_surface_color(container_alpha: int = 246) -> "QColor":
    """浮动卡 content 层的等价实底色（三层合成）

    层级：窗口 CONTENT_BG ← #chatFrame(CARD_BG a150) ← CardContainer(CARD_BG alpha)
    逐层 source-over 合成，得到 content 层应刷的实色。

    Args:
        container_alpha: 容器面板不透明度；覆盖层/停靠区为 246，普通容器为 232。
    """
    Colors.refresh()
    fg = Colors.CARD_BG.format(alpha=255)
    layer1 = opaque_surface_color(fg, 150, Colors.CONTENT_BG)
    return opaque_surface_color(fg, container_alpha, layer1.name())


def make_card_content_opaque(content, container_alpha: int = 246) -> bool:
    """给浮动卡内的滚动 content 刷等价实底（启用 Qt 滚动 blit）

    ★ 必须在 QScrollArea.setWidget(content) 之后调用。
    ★ 走 palette + autoFillBackground，QSS 无效（不改写 opaque 判定）。
    """
    try:
        from PyQt5.QtGui import QPalette

        content._drifox_card_surface_alpha = container_alpha
        color = card_container_surface_color(container_alpha)
        pal = content.palette()
        if content.autoFillBackground() and pal.color(QPalette.Window) == color:
            return True
        pal.setColor(QPalette.Window, color)
        content.setPalette(pal)
        content.setAutoFillBackground(True)
        return True
    except RuntimeError:
        return False  # widget 已销毁


def make_scroll_content_opaque(content, fg: str, alpha: int, backdrop: str) -> bool:
    """给滚动内容 widget 刷不透明实底（启用 Qt 滚动 blit 优化）。

    ★ 必须用 palette + autoFillBackground，不能用 setStyleSheet：QSS 背景由
    QStyleSheetStyle 在 paintEvent 内绘制，不改写 QWidget 的 opaque 判定，
    blit 仍被禁用（实测与透明时同为 30 次 paint/步）。

    ★ 调用点必须在该 widget 被 ``QScrollArea.setWidget()`` 之后：setWidget
    会把它 reparent 到视口并重置部分属性，提前设置会被清掉。

    Args:
        content: QScrollArea 的内容 widget。
        fg / alpha / backdrop: 见 opaque_surface_color。

    Returns:
        是否成功（content 已被 C++ 销毁时返回 False）。
    """
    try:
        color = opaque_surface_color(fg, alpha, backdrop)
        pal = content.palette()
        if content.autoFillBackground() and pal.color(content.backgroundRole()) == color:
            return True
        pal.setColor(content.backgroundRole(), color)
        content.setPalette(pal)
        content.setAutoFillBackground(True)
        return True
    except RuntimeError:
        return False  # widget 已销毁
