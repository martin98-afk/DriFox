# -*- coding: utf-8 -*-
"""输入框主题切换样式存活回归测试。

主题切换应保留业务控件自定义的透明背景和边框。
"""

import pytest
from plugins.qt_frontend.qt import Theme, setTheme

from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit

_MARK_INPUT = "background: transparent"  # DriFox 输入框样式特征（shorthand）
_MARK_COMBO = "border-radius: 10px"  # DriFox 下拉框特征圆角


def _assert_styles_alive(editor: SendableTextEdit, note: str):
    assert _MARK_INPUT in editor.styleSheet(), f"[{note}] 输入框自定义样式丢失"
    assert _MARK_COMBO in editor._agent_combo.styleSheet(), f"[{note}] 下拉框自定义样式丢失"


def test_custom_style_survives_theme_roundtrip(qapp):
    """主题 LIGHT/DARK 往返多次，自定义样式必须始终存活。"""
    setTheme(Theme.LIGHT)
    editor = SendableTextEdit()
    _assert_styles_alive(editor, "构造后")

    for theme in (Theme.DARK, Theme.LIGHT, Theme.DARK, Theme.LIGHT):
        setTheme(theme)
        _assert_styles_alive(editor, f"setTheme({theme})")


def test_refresh_style_keeps_custom_qss(qapp):
    """DriFox 刷新链（refresh_style）后样式仍存活且为最新内容。"""
    setTheme(Theme.DARK)
    editor = SendableTextEdit()
    editor.refresh_style()
    _assert_styles_alive(editor, "refresh_style 后")
    assert editor.styleSheet().rstrip().endswith("}")  # 结构完整性


def test_focus_hover_preserves_transparency(qapp):
    setTheme(Theme.LIGHT)
    editor = SendableTextEdit()
    editor.refresh_style()
    qss = editor.styleSheet()
    # 组合样式表中必须存在对 focus/hover 态的显式透明背景覆盖
    assert "QTextEdit:hover" in qss and "QTextEdit:focus" in qss
    assert qss.count("background: transparent") >= 3  # 基础 + hover/focus + disabled
