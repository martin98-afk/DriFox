import pytest
from PyQt5 import sip
from PyQt5.QtCore import QPoint, QPointF, Qt, QEvent, pyqtSignal
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtWidgets import QApplication, QWidget
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry, _DockedPlugin
from plugins.qt_frontend.widgets.cards.card_manager import CardManager
from plugins.qt_frontend.widgets.cards.card_dock_handle import CardDockHandle
from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow
from tests.widgets.test_floating_card_reopen_repro import _make_env, _drag_grip_to, _hover, _pump

def test_completion_session_bound_docked_then_trash(qtbot):
    tm, reg = _make_env("completion", "sess-demo", _make_card_cls())
    # 找 session_bound 注册参数
    info = reg.get_floating_cards()["sess-demo"]
    print("PROBE info attrs:", [k for k in dir(info) if not k.startswith("__")])
