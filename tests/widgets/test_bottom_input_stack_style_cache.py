# -*- coding: utf-8 -*-
"""输入舱样式刷新：状态未变时不得重复 setStyleSheet（QSS 重解析很贵）；
光晕段不受 QSS 短路影响（主题可能只改 glow preset）。"""
from unittest.mock import MagicMock

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow


class _Harness:
    _apply_bottom_input_stack_style = OpenAIChatToolWindow._apply_bottom_input_stack_style

    def __init__(self, with_underlay: bool = False):
        self._input_card = MagicMock()
        self._bottom_toolbar_strip = MagicMock()
        self._input_card_focused = False
        self._input_area_collapsed = False
        if with_underlay:
            self._input_glow_underlay = MagicMock()
            self._position_input_glow_underlay = MagicMock()


def test_same_state_skips_qss_reset():
    h = _Harness()
    h._apply_bottom_input_stack_style()
    card_calls = h._input_card.setStyleSheet.call_count
    strip_calls = h._bottom_toolbar_strip.setStyleSheet.call_count
    assert card_calls == 1 and strip_calls == 1

    h._apply_bottom_input_stack_style()
    assert h._input_card.setStyleSheet.call_count == card_calls, "状态未变不得重设输入卡 QSS"
    assert h._bottom_toolbar_strip.setStyleSheet.call_count == strip_calls, "状态未变不得重设工具栏 QSS"


def test_focus_change_resets_qss():
    h = _Harness()
    h._apply_bottom_input_stack_style()
    before = h._input_card.setStyleSheet.call_count
    h._apply_bottom_input_stack_style(focused=True)
    assert h._input_card.setStyleSheet.call_count == before + 1, "焦点变化必须刷新样式"


def test_collapse_change_resets_qss():
    h = _Harness()
    h._apply_bottom_input_stack_style()
    before = h._bottom_toolbar_strip.setStyleSheet.call_count
    h._input_area_collapsed = True
    h._apply_bottom_input_stack_style()
    assert h._bottom_toolbar_strip.setStyleSheet.call_count == before + 1, "折叠变化必须刷新样式"


def test_glow_refreshes_even_if_qss_unchanged():
    """QSS 未变时（主题只改 glow preset）光晕仍必须刷新。"""
    h = _Harness(with_underlay=True)
    h._apply_bottom_input_stack_style()
    h._input_glow_underlay.set_color.reset_mock()
    h._position_input_glow_underlay.reset_mock()

    h._apply_bottom_input_stack_style()

    h._input_glow_underlay.set_color.assert_called_once()
    h._position_input_glow_underlay.assert_called_once()
