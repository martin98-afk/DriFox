# -*- coding: utf-8 -*-
"""为外观设置页提供主题预览数据。缩略图由页面的后台任务解码。"""

from __future__ import annotations

import os

from PyQt5.QtCore import QSize
from PyQt5.QtGui import QGuiApplication

from ....utils.theme_manager import theme_manager

_PREVIEW_CACHE_TILE_W = 480
_PREVIEW_CACHE_TILE_H = 140


def _preview_cache_target_size(dpr: float) -> QSize:
    """按设备像素比计算 Qt 预览尺寸。DPR 为 3 时 ARGB32 图像约占 2.42 MB。"""
    d = max(1.0, float(dpr))
    return QSize(round(_PREVIEW_CACHE_TILE_W * d), round(_PREVIEW_CACHE_TILE_H * d))


def _max_screen_dpr() -> float:
    """多屏取最大设备像素比，避免在高清副屏放大低分辨率预览。"""
    screens = QGuiApplication.screens()
    if not screens:
        return 1.0
    return max(1.0, max(s.devicePixelRatio() for s in screens))


def _resolve_theme_image_source(entry: dict) -> str | None:
    """保留 Qt 资源路径和跨主题共享的相对路径，例如 ../../assets/x.jpg。"""
    spec = entry.get("image")
    if not spec:
        return None
    spec_str = str(spec)
    if spec_str.startswith(":/") or spec_str.startswith("qrc:"):
        return spec_str
    theme_id = entry.get("id", "")
    theme_dir = theme_manager.get_theme_dir(theme_id)
    if not theme_dir:
        return None
    if os.path.isabs(spec_str):
        return spec_str if os.path.exists(spec_str) else None
    candidate = os.path.normpath(os.path.join(str(theme_dir), spec_str))
    return candidate if os.path.exists(candidate) else None


def _first_background(backgrounds: dict) -> dict:
    """取第一个「启用且有视觉素材」的背景区域

    素材 = 静态 image 或动画 animation.src（纯动画 WebP 主题没有静态图，
    预览用动画首帧兜底，2026-11-08 lucy-edgerunner 预览全黑实证）。

    顺序有意让 scene 优先于 window：window 常被主题用作极低不透明度的
    装饰底纹（例如 `:/icons/fox_bg.png` + opacity 0.03），拿它当主题卡
    预览会得到一张近乎空白的缩略图，而 scene 才是主题真正的视觉主张。
    """
    for key in ("scene", "window", "chat_area", "sidebar"):
        area = backgrounds.get(key) or {}
        anim = area.get("animation") or {}
        has_visual = area.get("image") or (anim.get("src") and anim.get("enabled", True))
        if has_visual and area.get("enabled", True):
            return area
    return {}


def _has_animation(backgrounds: dict) -> bool:
    """主题是否配了动态背景（新 schema 的 animation，任意区域）

    scene 与 chat 归一化后是同一对象，列全是为兼容只写旧名的主题。
    """
    for key in ("chat", "scene", "window", "sidebar"):
        anim = (backgrounds.get(key) or {}).get("animation")
        if anim and anim.get("src") and anim.get("enabled", True):
            return True
    return False


def collect_theme_entries(is_light: bool) -> list[dict]:
    """采集当前深浅模式下的主题预览条目。

    每项：{id, name, grad_start, grad_end, accent, image, image_opacity}。
    深浅过滤口径与 ThemeManager.is_light_theme 一致：浅色模式只列浅色主题。
    """
    entries: list[dict] = []
    for theme_id, name in theme_manager.list_themes().items():
        if bool(theme_manager.is_light_theme(theme_id)) != bool(is_light):
            continue
        theme = theme_manager.get_theme(theme_id) or {}
        window = theme.get("window") or {}
        colors = theme.get("colors") or {}
        backgrounds = theme_manager.get_theme_backgrounds(theme_id)
        background = _first_background(backgrounds)
        overlay = backgrounds.get("overlay") or {}
        music = backgrounds.get("music") or {}
        entries.append(
            {
                "id": theme_id,
                "name": name,
                "grad_start": window.get("gradient_start"),
                "grad_end": window.get("gradient_end"),
                "accent": colors.get("accent") or colors.get("border_accent"),
                # 纯动画主题（只有 animation.src 无静态 image）用动画首帧做预览：
                # QImage 读动画 WebP 默认解出第一帧静态图，Qt 内置解码零依赖
                "image": background.get("image") or (background.get("animation") or {}).get("src"),
                "image_opacity": background.get("opacity") or 0.0,
                # 角标：主题是否自带动态背景 / 背景音乐（贴图左上角标注）。
                # 动态背景有两种承载：旧 overlay.video 与新 animation（动画 WebP），
                # 后者不依赖系统解码器，是现在的主路径。
                "has_video": (bool(overlay.get("video")) and overlay.get("enabled", True) is not False)
                or _has_animation(backgrounds),
                "has_music": bool(music.get("tracks")) and music.get("enabled", True) is not False,
            }
        )
    return entries
