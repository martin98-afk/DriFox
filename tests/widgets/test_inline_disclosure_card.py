"""真实消息卡片内的任务折叠：验证中间帧、反向、动态增行与减少动效。

任务列表面板现由 system-core 插件提供（``plugins/system-core/ui/todo_panel.py``），
经通用内嵌面板槽位挂载；本测试直接按槽位契约把面板挂到卡片上，验证折叠动画
与卡片高度的联动。
"""

import importlib.util
from pathlib import Path

from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.message_card import MessageCard


def _todos(n):
    return [{"content": f"测试任务 {i}", "status": "pending"} for i in range(n)]


def _load_todo_panel_cls():
    path = Path(__file__).resolve().parents[2] / "plugins" / "system-core" / "ui" / "todo_panel.py"
    spec = importlib.util.spec_from_file_location("_test_system_core_todo_panel_disclosure", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.InlineTodoPanel


def _attach_panel(card):
    """按通用内嵌面板槽位契约把任务看板挂到卡片（等价插件注册后的 ensure）"""
    panel = _load_todo_panel_cls()(card._assistant_bubble)
    panel.heightChanged.connect(lambda _pid="todo": card._on_inline_panel_height_changed(_pid))
    bubble_lay = card._assistant_bubble.layout()
    if bubble_lay is not None:
        bubble_lay.insertWidget(1, panel)
        card._inline_panel_host = bubble_lay
    card._inline_panels["todo"] = panel
    card._inline_panel_height_cache.setdefault("todo", 0)
    return panel


def test_expanded_todo_list_does_not_fill_bottom_aligned_chat(qapp):
    host = QWidget()
    layout = QVBoxLayout(host)
    layout.setAlignment(Qt.AlignBottom)  # 与聊天区内容不足一屏时一致
    card = MessageCard(role="assistant", model_name="test-model")
    layout.addWidget(card)
    host.resize(640, 720)
    host.show()
    try:
        panel = _attach_panel(card)
        panel.update_todos(_todos(4))
        QTest.qWait(20)
        collapsed_height = card.height()
        panel._set_collapsed(False)
        QTest.qWait(20)
        body = panel._list_wrap
        assert body.height() == body.sizeHint().height()
        assert card.height() == card.sizeHint().height()
        assert card.height() > collapsed_height

        # 切走再切回后，列表仍按任务行占高。
        host.hide()
        host.show()
        QTest.qWait(20)
        assert body.height() == body.sizeHint().height()
        panel._set_collapsed(True)
        QTest.qWait(20)
        assert card.height() == collapsed_height
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_todo_collapse_clips_rows_without_changing_spacing(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    host = QWidget()
    qtbot.addWidget(host)
    panel = _load_todo_panel_cls()(host)
    QVBoxLayout(host).addWidget(panel, 0, Qt.AlignTop)
    host.resize(640, 720)
    panel.update_todos(_todos(6))
    panel._set_collapsed(False)
    host.show()
    qtbot.waitExposed(host)
    body = panel._list_wrap
    rows = [panel._list_layout.itemAt(i).widget() for i in range(6)]
    original = [row.geometry() for row in rows]
    full = body.height()
    panel._on_collapse_clicked()
    anim = panel._motion._anim
    anim.pause()
    anim.setCurrentTime(anim.duration() // 2)
    qtbot.waitUntil(lambda: 0 < body.height() < full)
    assert [row.geometry() for row in rows] == original


def test_real_card_disclosure_frames_and_reversal(qapp, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    host = QWidget()
    layout = QVBoxLayout(host)
    card = MessageCard(role="assistant", model_name="test-model")
    layout.addWidget(card)
    layout.addStretch(1)
    host.resize(640, 720)
    host.show()
    try:
        panel = _attach_panel(card)
        panel.update_todos(_todos(6))
        QTest.qWait(20)
        collapsed = card.height()
        QTest.keyClick(panel._collapse_btn, Qt.Key_Return)
        QTest.qWait(65)
        mid = card.height()
        assert mid > collapsed
        cap = panel._list_wrap.maximumHeight()
        assert 0 < cap < panel._list_wrap.sizeHint().height()
        QTest.keyClick(panel._collapse_btn, Qt.Key_Space)
        assert abs(panel._list_wrap.maximumHeight() - cap) <= 1
        QTest.qWait(Animations.EXIT_MS + 60)
        assert card.height() == collapsed
        panel._collapse_btn.click()
        QTest.qWait(50)
        panel.update_todos(_todos(10))
        QTest.qWait(Animations.ENTER_MS + 80)
        assert card.height() > mid
        assert panel._list_wrap.height() >= panel._list_wrap.sizeHint().height()
        assert panel._list_wrap.maximumHeight() == 16777215
        monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: False))
        panel._collapse_btn.click()
        assert panel._list_wrap.isHidden()
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()
