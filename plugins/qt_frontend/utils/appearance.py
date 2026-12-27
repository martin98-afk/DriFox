"""Qt 字体、图标引擎和主题缓存。"""

from collections import OrderedDict

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QFont, QIcon, QIconEngine


def load_icon_resources():
    from . import icons_light_rc, icons_rc  # noqa: F401


# ICON_NAME_TO_FILE 延迟到 _ThemeIconEngine._find_icon_file() 中导入，
# 避免模块启动时加载 icon 映射表

# 浅色图标映射（按需导入，避免循环）

# 浅色图标映射（按需导入，避免循环）
_ICON_NAME_TO_FILE_LIGHT = None


def _get_light_icon_map():
    """懒加载浅色图标映射"""
    global _ICON_NAME_TO_FILE_LIGHT
    if _ICON_NAME_TO_FILE_LIGHT is None:
        try:
            from .icon_name_map_light import ICON_NAME_TO_FILE_LIGHT as m
            _ICON_NAME_TO_FILE_LIGHT = m
        except ImportError:
            _ICON_NAME_TO_FILE_LIGHT = {}
    return _ICON_NAME_TO_FILE_LIGHT


# 图标缓存（仅按 icon_name 缓存 QIcon，theme 感知由 QIconEngine 处理）
# LRU 缓存（max 256），超限驱逐最久未访问条目，避免图标字典无限膨胀。
_ICON_CACHE: OrderedDict = OrderedDict()
_ICON_CACHE_MAX = 256


# 主题感知图标缓存：key=(icon_name, is_light)。
# [PERF] 原 `_load()` 注释自承「无缓存，每次调用都检查」——即每次 paint 都执行
# `QIcon(":/icons/xxx.svg")`：从 qrc 读取数据 + 解析 SVG。自绘控件
# （CustomTitleBar 的 3 个系统按钮、main_widget._ThemedIconLabel 等）每次重绘
# 都会走到这里，是重绘路径的固定开销。
# 缓存按 (名称, 主题) 分桶：主题切换由 `key()` 实时判定驱动 Qt pixmap 缓存失效，
# 随后 `_load()` 用新的 is_light 命中另一个分桶 —— 语义与无缓存版本完全一致。
_ICON_ENGINE_CACHE: OrderedDict = OrderedDict()
_ICON_ENGINE_CACHE_MAX = 512


class _ThemeIconEngine(QIconEngine):
    """主题感知图标引擎 — 每次 paint 时自动根据当前主题加载对应颜色图标。

    Qt 内部通过 key() 缓存 pixmap。key() 包含 light/dark 标识，
    主题切换后 key 变化 → Qt 自动重新请求 pixmap → 图标自动适配。
    """

    def __init__(self, icon_name: str):
        super().__init__()
        self._icon_name = icon_name

    def _load(self) -> QIcon:
        """根据当前主题加载正确颜色的图标（按 (名称, 主题) 缓存）。"""
        is_light = _is_current_theme_light()
        cache_key = (self._icon_name, is_light)
        cached = _ICON_ENGINE_CACHE.get(cache_key)
        if cached is not None:
            return cached
        icon = self._load_uncached(is_light)
        _ICON_ENGINE_CACHE[cache_key] = icon
        if len(_ICON_ENGINE_CACHE) > _ICON_ENGINE_CACHE_MAX:
            _ICON_ENGINE_CACHE.popitem(last=False)
        return icon

    def _load_uncached(self, is_light: bool) -> QIcon:
        """真正执行一次图标加载（缓存未命中时调用）。"""
        # 首个请求可能早于 AppIcon 导入，否则会把应用图标当作搜索等控件图标缓存。
        load_icon_resources()
        from .icon_name_map import ICON_NAME_TO_FILE

        prefix = ":/icons_light" if is_light else ":/icons"

        # 浅色模式：优先查浅色映射表
        if is_light:
            light_map = _get_light_icon_map()
            if self._icon_name in light_map:
                path = f"{prefix}/{light_map[self._icon_name]}"
                icon = QIcon(path)
                if not icon.isNull():
                    return icon

        # 通用映射表 / 浅色回退
        filename = ICON_NAME_TO_FILE.get(self._icon_name)
        if filename:
            path = f":/icons/{filename}"
            icon = QIcon(path)
            if not icon.isNull():
                return icon

        # fallback
        try:
            from .app_icon import AppIcon
            return AppIcon.APPLICATION.icon()
        except Exception:
            pass
        return QIcon()

    def paint(self, painter, rect, mode, state):
        self._load().paint(painter, rect, Qt.AlignmentFlag.AlignCenter, mode, state)

    def pixmap(self, size, mode, state):
        return self._load().pixmap(size, mode, state)

    def clone(self):
        return _ThemeIconEngine(self._icon_name)

    def key(self):
        # 主题切换后 key 变化 → Qt pixmap 缓存自动失效
        is_light = _is_current_theme_light()
        return f"_ThemeIconEngine:{self._icon_name}:{'light' if is_light else 'dark'}"


def get_icon(icon_name: str) -> QIcon:
    """
    从 Qt 资源系统加载图标（主题感知，自动适配浅色/深色）

    使用 _ThemeIconEngine 实现：主题切换后无需刷新 widget，
    Qt 内部 pixmap 缓存自动失效，下次 paint 时加载正确颜色。

    Args:
        icon_name: 图标名（不含扩展名），如 "copy"

    Returns:
        QIcon 实例
    """
    if icon_name in _ICON_CACHE:
        _ICON_CACHE.move_to_end(icon_name)
        return _ICON_CACHE[icon_name]

    icon = QIcon(_ThemeIconEngine(icon_name))
    _ICON_CACHE[icon_name] = icon
    if len(_ICON_CACHE) > _ICON_CACHE_MAX:
        _ICON_CACHE.popitem(last=False)
    return icon


def _is_current_theme_light() -> bool:
    """判断当前主题是否为浅色模式"""
    try:
        from .theme_manager import theme_manager
        return theme_manager.is_light_theme()
    except Exception as e:
        import logging
        _log = logging.getLogger(__name__)
        _log.warning(f"[utils] is_light_theme check failed, fallback to dark: {e}")
        return False


def invalidate_icon_cache():
    """清除图标缓存（主题切换时调用，已不再必需——引擎自动感知）"""
    global _ICON_CACHE
    _ICON_CACHE.clear()
    _ICON_ENGINE_CACHE.clear()


def get_unified_font(size=10, bold=False):
    """Get font with unified font family configured by user"""
    from .design_tokens import _get_global_font, scale_font_size

    font = QFont(_get_global_font(), scale_font_size(size))
    if bold:
        font.setBold(True)
    return font


_cached_font_family_css: str | None = None


def get_font_family_css() -> str:
    """获取 CSS font-family 字符串，用于 stylesheet 中保持字体统一（缓存）

    字体设置仅在用户更改配置时变化，缓存后由 invalidate_font_cache() 失效。
    """
    global _cached_font_family_css
    if _cached_font_family_css is not None:
        return _cached_font_family_css
    from .design_tokens import _get_global_font

    _cached_font_family_css = f"font-family: '{_get_global_font()}';"
    return _cached_font_family_css


def invalidate_font_family_css_cache() -> None:
    """字体 CSS 缓存失效（与 design_tokens.invalidate_font_cache 配合使用）"""
    global _cached_font_family_css
    _cached_font_family_css = None
