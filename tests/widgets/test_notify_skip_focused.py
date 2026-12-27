# -*- coding: utf-8 -*-
"""通知「窗口在焦点时不通知」配置开关。"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow


def _stub(skip_focused: bool):
    inst = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    inst.cfg = SimpleNamespace(llm_notify_skip_focused=SimpleNamespace(value=skip_focused))
    inst.homepage = None
    win = MagicMock()
    win.isVisible.return_value = True
    win.isMinimized.return_value = False
    inst.window = MagicMock(return_value=win)
    inst._is_window_in_foreground_native = MagicMock(return_value=True)
    return inst


def test_skip_focused_off_notifies_even_when_foreground():
    inst = _stub(False)
    assert inst._should_show_inactive_notification() is True


def test_skip_focused_on_suppresses_when_foreground():
    inst = _stub(True)
    assert inst._should_show_inactive_notification() is False


def test_config_item_default_enabled():
    from plugins.foundation.utils.config import Settings

    assert Settings.get_instance().llm_notify_skip_focused.value is True
