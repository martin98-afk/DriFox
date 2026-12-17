# -*- coding: utf-8 -*-
"""qfluentwidgets 图标缓存补丁的正确性回归。

补丁动机见 ``app/core/infra/qfluentwidgets_compat.patch_qfluentwidgets_icon_cache``：
上游 ``FluentIconBase.icon(color=...)`` 每次都 QDomDocument 解析整个 SVG 并新建
SvgIconEngine，主题切换时每个彩色图标重走一遍（实测单次 52.6ms）。

本测试锁住两条**正确性**约束，防止缓存把不同颜色/主题的图标混为一谈：

1. 同 (图标, 主题, 颜色) 必须命中同一 QIcon 对象（缓存生效）。
2. 不同颜色必须拿到**不同**图标，且渲染出的像素确实不同。

第 2 条是真实踩过的坑：缓存键最初用 ``str(color)``，而 PyQt 的 QColor 没有
``__str__``，``str()`` 返回 ``<QColor object at 0x...>`` 对象地址 —— 前一个
QColor 被回收后新对象可能复用同一地址，导致红/绿拿到同一个 QIcon（像素完全
相同）。改用 ``rgba()`` 整数值后修复。
"""
from __future__ import annotations

import pytest


@pytest.fixture()
def patched_icons(qapp):
    """安装图标缓存补丁并返回 AppIcon（幂等，重复安装无害）。"""
    from app.core.infra.qfluentwidgets_compat import patch_qfluentwidgets_icon_cache

    patch_qfluentwidgets_icon_cache()
    patch_qfluentwidgets_icon_cache()  # 幂等性
    from app.utils.app_icon import AppIcon

    return AppIcon


def test_same_args_hit_cache(patched_icons):
    """同 (图标, 颜色) 必须返回同一对象，否则缓存没生效。"""
    from PyQt5.QtGui import QColor

    a = patched_icons.SEND.icon(color=QColor("#ff0000"))
    b = patched_icons.SEND.icon(color=QColor("#ff0000"))
    assert a is b


def test_different_colors_yield_different_icons(patched_icons):
    """不同颜色必须拿到不同图标——这是 str(QColor) 键冲突的直接回归。"""
    from PyQt5.QtGui import QColor

    red = patched_icons.SEND.icon(color=QColor("#ff0000"))
    green = patched_icons.SEND.icon(color=QColor("#00ff00"))
    assert red is not green
    # 颜色对象被回收后重建同色，仍应命中缓存而非串色
    red_again = patched_icons.SEND.icon(color=QColor("#ff0000"))
    assert red_again is red


def test_rendered_pixels_differ_by_color(patched_icons):
    """渲染结果必须真的不同：只比对象身份会被「空图标」骗过。"""
    from PyQt5.QtGui import QColor

    red_pix = patched_icons.SEND.icon(color=QColor("#ff0000")).pixmap(23, 23)
    green_pix = patched_icons.SEND.icon(color=QColor("#00ff00")).pixmap(23, 23)
    assert not red_pix.isNull()
    assert not green_pix.isNull()
    assert red_pix.toImage() != green_pix.toImage()


def test_theme_argument_participates_in_key(patched_icons):
    """theme 必须参与缓存键：深浅主题的同一图标不能互相顶替。"""
    from PyQt5.QtGui import QColor
    from qfluentwidgets import Theme

    dark = patched_icons.SEND.icon(theme=Theme.DARK, color=QColor("#ff0000"))
    light = patched_icons.SEND.icon(theme=Theme.LIGHT, color=QColor("#ff0000"))
    assert not dark.pixmap(23, 23).isNull()
    assert not light.pixmap(23, 23).isNull()
    assert dark is not light


def test_no_color_still_works(patched_icons):
    """不传 color（走 path 分支）不能被缓存逻辑破坏。"""
    icon = patched_icons.SEND.icon()
    assert not icon.pixmap(23, 23).isNull()


def test_auto_theme_switches_icon(patched_icons, monkeypatch):
    """Theme.AUTO 的解析依赖当前深浅，缓存键必须带上实际状态。

    真实踩过的坑：AUTO 的 SVG 路径由 ``getIconColor → isDarkTheme()`` 动态
    决定（深色取 :/icons 白图标，浅色取 :/icons_light 黑图标）。缓存键若只有
    ``Theme.AUTO`` 这个固定值，主题切换后仍返回旧主题解析出的 QIcon —— 实测
    胶囊图标在深色主题下隐形（``test_theme_refresh_mcp_and_mention_icon.py::
    test_icon_pixmap_changes_with_theme`` 也锁这条）。
    """
    import qfluentwidgets.common.icon as qicon_mod

    monkeypatch.setattr(qicon_mod, "isDarkTheme", lambda: False)
    light = patched_icons.SEND.icon()
    light_path = patched_icons.SEND.path()

    monkeypatch.setattr(qicon_mod, "isDarkTheme", lambda: True)
    dark = patched_icons.SEND.icon()
    dark_path = patched_icons.SEND.path()

    # 深浅主题解析到不同 SVG 资源（:/icons_light 黑图标 vs :/icons 白图标）
    assert light_path != dark_path, "AUTO 主题未解析到不同资源"
    # 缓存必须区分深浅，否则返回旧主题的 QIcon
    assert light is not dark, "AUTO 主题切换后仍命中旧缓存"
    assert not light.pixmap(23, 23).isNull()
    assert not dark.pixmap(23, 23).isNull()

def test_no_arg_icon_does_not_poison_qicon_theme(patched_icons, monkeypatch):
    """深色下先调无参 icon()，不能把 qicon() 也带成浅色 #333。

    补丁形参默认 theme=None，原样传进上游 path() 会落进 getIconColor 的
    else 分支恒取 :/icons_light 黑图标；且与 AUTO 共用缓存键，把 qicon()
    的深色白图标污染成黑图标（设置导航插件设置/更新等图标变暗的根因）。
    """
    import qfluentwidgets.common.icon as qicon_mod

    monkeypatch.setattr(qicon_mod, "isDarkTheme", lambda: True)
    patched_icons.TAG.icon()  # 无参调用必须先于 qicon()
    img = patched_icons.TAG.qicon().pixmap(18, 18).toImage()
    reds = [
        img.pixelColor(x, y).red()
        for y in range(img.height())
        for x in range(img.width())
        if img.pixelColor(x, y).alpha() > 200
    ]
    assert reds and max(reds) == 255
