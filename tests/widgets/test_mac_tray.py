"""通过替身验证本地事件的分派和消费，不向桌面发送输入。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.qt_frontend.mac_tray import _dispatch_right_click


class _StatusButton(Mock):
    pass


@pytest.fixture
def click():
    event, icon = Mock(), Mock()
    view = event.window().contentView()
    view.frame.return_value = SimpleNamespace(
        origin=SimpleNamespace(x=0, y=0), size=SimpleNamespace(width=38, height=32)
    )
    button = _StatusButton()
    view.hitTest_.return_value = button
    icon.toolTip.return_value = button.toolTip.return_value = "Drifox"
    return event, icon, button


def test_right_down_dispatches_menu_once_without_a_mouse_up(click):
    event, icon, button = click
    assert _dispatch_right_click(event, icon, _StatusButton) is None
    button.sendAction_to_.assert_called_once_with(button.action(), button.target())
    event.window().contentView().hitTest_.assert_called_once_with((19, 16))


def test_unrelated_right_clicks_stay_with_appkit(click):
    event, icon, button = click
    button.toolTip.return_value = "other"
    assert _dispatch_right_click(event, icon, _StatusButton) is event
    event.window().contentView().hitTest_.return_value = Mock()
    assert _dispatch_right_click(event, icon, _StatusButton) is event
    event.window.return_value = None
    assert _dispatch_right_click(event, icon, _StatusButton) is event
    button.sendAction_to_.assert_not_called()


def test_missing_or_unhandled_action_uses_system_fallback(click):
    event, icon, button = click
    button.action.return_value = None
    assert _dispatch_right_click(event, icon, _StatusButton) is event
    button.sendAction_to_.assert_not_called()
    button.action.return_value = "action"
    button.sendAction_to_.return_value = False
    assert _dispatch_right_click(event, icon, _StatusButton) is event
