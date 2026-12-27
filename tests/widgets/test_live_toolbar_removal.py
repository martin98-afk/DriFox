"""同一轮撤回动态按钮与类定义时，布局接管释放，事务仍可回滚。"""

import ast
from types import ModuleType

from PyQt5 import sip
from PyQt5.QtWidgets import QHBoxLayout, QPushButton, QWidget

from drifox_zero.loaders.live_source import Change, ReloadTransaction
from plugins.qt_frontend import live_ui


def test_withdraw_toolbar_button_and_definition_together(qtbot):
    class Toolbar:
        pass

    class Probe(QPushButton):
        pass

    module = ModuleType(__name__)
    setattr(module, "Probe", Probe)
    host = QWidget()
    qtbot.addWidget(host)
    row = QHBoxLayout(host)
    setattr(host, "_mounted_ui_modules", {"toolbar": Toolbar()})
    empty = ast.parse("def build(self, host): pass").body[0]
    source = "def build(self, host):\n    host.extra = Probe()\n    host.layout().addWidget(host.extra)"
    added = ast.parse(source).body[0]
    with ReloadTransaction() as undo:
        live_ui.refresh([Change(module, Toolbar, "build", empty, added)], undo)
        undo.commit()

    button = vars(host)["extra"]
    remove = Change(module, Toolbar, "build", added, empty)
    withdraw = Change(module, module, "Probe", ast.parse("class Probe: pass").body[0], None, Probe)
    for commit in (False, True):
        with ReloadTransaction() as undo:
            # 引擎先撤回定义，再通知前端同步布局。已脱离布局的按钮仍存活到提交。
            undo.callback(setattr, module, "Probe", Probe)
            delattr(module, "Probe")
            live_ui.refresh([remove, withdraw], undo)
            assert not hasattr(host, "extra") and row.count() == 0
            assert not sip.isdeleted(button)
            if commit:
                undo.commit()
        if not commit:
            assert vars(host)["extra"] is button and row.indexOf(button) == 0
            assert "_live_retired" not in vars(button)
    qtbot.waitUntil(lambda: sip.isdeleted(button))
