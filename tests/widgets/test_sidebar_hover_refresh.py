"""历史页虚拟列表更新已悬停的同一行时，悬浮卡也要随之更新。"""

from PyQt5.QtCore import QEvent, QObject
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets import tab_hover_card


class _PaintProbe(QObject):
    def __init__(self):
        super().__init__()
        self.frames = []

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Paint:
            self.frames.append((obj._payload["state"], obj._lines[0]))
        return False


def test_visible_preview_refreshes_state_and_title(qapp, qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    anchor = QWidget()
    anchor.resize(240, 680)
    qtbot.addWidget(anchor)
    anchor.show()
    preview = tab_hover_card.TabHoverCard()
    qtbot.addWidget(preview)
    probe = _PaintProbe()
    preview.installEventFilter(probe)
    payload = dict(title="最近的工作任务", project="测试项目", state="streaming", time="刚刚")

    def refresh():
        preview.show_for_row(anchor, 40, 75, payload)
        # 仅验证后台更新。无需依赖系统指针是否真的停在模拟行上。
        preview._guard.stop()
        qapp.processEvents()

    refresh()
    assert probe.frames[-1] == ("streaming", "最近的工作任务")
    lines, geometry = preview._lines, preview.geometry()
    payload["state"] = "idle"
    refresh()
    assert probe.frames[-1] == ("idle", "最近的工作任务")
    assert preview._lines is lines and preview.geometry() == geometry
    payload["title"] = "更新后的工作任务"
    refresh()
    assert probe.frames[-1] == ("idle", "更新后的工作任务")
    assert preview.geometry() == geometry

    # 相同数据，外观已变更时仍须重新解析配色。
    monkeypatch.setattr(tab_hover_card, "current_theme", lambda: {"text_primary": "#358fa2"})
    refresh()
    assert preview._c_text.name() == "#358fa2"
    preview.hide_card()
