# -*- coding: utf-8 -*-
"""test_arc_stack.py — 助手选择与新建交互测试（QApplication 必需）。"""

import importlib.util
import os
import sys
import types
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt5.QtWidgets")

from PyQt5.QtWidgets import QApplication  # noqa: E402

_APP = QApplication.instance() or QApplication([])

_ROOT = Path(__file__).resolve().parents[3]
_UI_DIR = _ROOT / "plugins" / "assistant_hub" / "ui"

# 构造临时包 ui_plugin_assistant_hub（对齐主程序 UI 插件加载前缀，保留相对导入）
_pkg_name = "ui_plugin_assistant_hub"
if _pkg_name not in sys.modules:
    pkg = types.ModuleType(_pkg_name)
    pkg.__path__ = [str(_UI_DIR)]
    sys.modules[_pkg_name] = pkg


def _load(name: str, file: str):
    full = f"{_pkg_name}.{name}"
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, str(_UI_DIR / file))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    return mod


_avatar = _load("assistant_avatar", "assistant_avatar.py")  # noqa: F841 确保 RoundAvatar 先注册
m = _load("arc_stack", "arc_stack.py")


def test_stack_build_and_signals(qtbot=None):
    stack = m.ArcCardStack()
    stack.resize(520, m.CONTAINER_H)
    stack.set_assistants(
        [
            {"id": "a", "name": "小狐", "color": "#7C3AED", "avatar_path": ""},
            {"id": "b", "name": "hanako", "color": "#DB2777", "avatar_path": ""},
            {"id": "c", "name": "build", "color": "#0284C7", "avatar_path": ""},
        ]
    )
    assert len(stack._cards) == 3
    assert stack._add_card is not None
    # 首次绘制即显示名称和独立的新建按钮，不依赖指针悬停。
    xs = [c.x() for c in [*stack._cards, stack._add_card]]
    assert xs[1] - xs[0] == m.SPREAD_STEP == xs[2] - xs[1]
    assert xs[-1] - xs[-2] >= m.CARD_W
    # 信号
    got = []
    stack.selectionChanged.connect(got.append)
    stack._on_card_clicked("b")
    assert got == ["b"]
    created = []
    stack.createRequested.connect(lambda: created.append(1))
    stack._add_card.clicked.emit()
    assert created == [1]


def test_card_states():
    card = m._AgentCard("x", "测试", "#123456", "")
    card.set_selected(True)
    card.set_primary(True)
    assert card._selected and card._primary


def test_narrow_stack_keeps_selection_and_add_reachable(qtbot):
    from PyQt5.QtCore import Qt

    stack = m.ArcCardStack()
    qtbot.addWidget(stack)
    stack.resize(360, m.CONTAINER_H)
    stack.set_assistants([{"id": f"a{i}", "name": f"助手{i}"} for i in range(20)])
    stack.show()
    qtbot.waitUntil(lambda: stack.verticalScrollBar().maximum() > 0)
    assert stack.height() <= m.CONTAINER_H + m.CARD_H
    cards = [*stack._cards, stack._add_card]
    for i, card in enumerate(cards):
        assert card.x() >= 0 and card.geometry().right() < stack.viewport().width()
        assert all(not card.geometry().intersects(other.geometry()) for other in cards[:i])
        if i:
            assert card.y() >= cards[i - 1].y()
    stack.set_selected("a19")
    selected = stack._cards[-1]
    assert selected.visibleRegion().contains(selected.rect().center())
    stack.resize(260, stack.height())
    qtbot.waitUntil(lambda: selected.visibleRegion().contains(selected.rect().center()))
    stack.set_name("a19", "很长的助手名字也能完整查看")
    assert selected.accessibleName() == selected.toolTip() == selected.name
    assert stack._add_card.accessibleName() == "新建助手"
    with qtbot.waitSignal(stack.createRequested):
        qtbot.keyClick(stack._add_card, Qt.Key_Return)
    with qtbot.waitSignal(stack.selectionChanged) as picked:
        qtbot.keyClick(stack._cards[1], Qt.Key_Space)
    assert picked.args == ["a1"]
    stack.set_assistants([{"id": "only", "name": "唯一助手"}])
    qtbot.waitUntil(lambda: stack.verticalScrollBar().maximum() == 0)
    assert stack.height() == m.CONTAINER_H


def test_new_assistant_rejects_empty_name_and_submits_once(qtbot):
    from PyQt5.QtCore import Qt
    from PyQt5.QtWidgets import QPushButton, QWidget

    owner = QWidget()
    qtbot.addWidget(owner)
    owner.resize(680, 480)
    owner.show()
    dlg = _load("rename_dialog", "rename_dialog.py").RenameDialog("新建助手", parent=owner)
    dlg.show()
    confirm = next(b for b in dlg.findChildren(QPushButton) if b.isDefault())
    names = []
    dlg.confirmed.connect(names.append)
    dlg._input.setText("   ")
    assert not confirm.isEnabled()
    qtbot.keyClick(dlg._input, Qt.Key_Return)
    assert dlg.isVisible() and not names
    dlg._input.setText("  翻译官  ")
    assert confirm.isEnabled()
    qtbot.keyClick(dlg._input, Qt.Key_Return)
    qtbot.waitUntil(dlg.isHidden)
    assert names == ["翻译官"]


def test_stack_avoids_wrapping_only_the_add_button(qtbot):
    stack = m.ArcCardStack()
    qtbot.addWidget(stack)
    stack.resize(510, m.CONTAINER_H)
    stack.set_assistants([{"id": str(i), "name": f"助手{i}"} for i in range(5)])
    stack.show()
    qtbot.waitUntil(lambda: stack.isVisible())
    assert stack.height() == m.CONTAINER_H
    assert stack._add_card.y() == stack._cards[0].y()
    assert stack._cards[-1].geometry().right() < stack._add_card.x()
    assert stack._add_card.geometry().right() < stack.viewport().width()


def test_reduced_motion_interrupts_avatar_animation(qtbot, monkeypatch):
    from PyQt5.QtCore import QAbstractAnimation

    card = m._AgentCard("test", "测试", "#123456", "")
    qtbot.addWidget(card)
    card.show()
    monkeypatch.setattr(m.Animations, "motion_enabled", lambda: True)
    card.set_selected(True)
    card.set_hover_lift(True)
    assert card.scale_anim.state() == card.lift_anim.state() == QAbstractAnimation.Running
    monkeypatch.setattr(m.Animations, "motion_enabled", lambda: False)
    card.set_selected(False)
    card.set_hover_lift(False)
    assert card.scale_anim.state() == card.lift_anim.state() == QAbstractAnimation.Stopped
    assert (card._scale, card._lift) == (1.0, 0)
