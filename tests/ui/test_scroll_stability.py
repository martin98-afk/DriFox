"""对话区滚动稳定性（离屏主窗口）。"""

import pytest
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication, QWidget

from tests.ui.test_history_first_paint import _make_messages, _reset_to_empty_session, _seed_history

pytestmark = pytest.mark.ui


def _wheel(mw, dy):
    viewport = mw.chat_scroll_area.viewport()
    pos = viewport.rect().center()
    event = QWheelEvent(
        pos, viewport.mapToGlobal(pos), QPoint(0, dy), QPoint(), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False
    )
    QApplication.sendEvent(viewport, event)


def test_idle_probe(ui_app, qtbot, monkeypatch):
    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(mw)
    bar = mw.chat_scroll_area.verticalScrollBar()
    trace = []
    def record(*args):
        trace.append((bar.value(),bar.maximum(),mw._landed_bottom_value(),mw._should_follow_bottom(),bool(mw.__dict__.get("_viewport_reading_anchor"))))
    bar.valueChanged.connect(record)
    bar.rangeChanged.connect(record)
    try:
        mw._switch_to_session_by_id(_seed_history(mw, _make_messages(50, True), "idle"))
        qtbot.wait(3200)
        for action in ["up","down","app","grow","grow","app"]:
            trace.clear()
            record()
            if action=="up":
                _wheel(mw, 225)
            if action=="down":
                _wheel(mw,-230)
            if action=="grow":
                extra = QWidget()
                extra.setFixedHeight(450)
                mw.chat_layout.addWidget(extra)
            if action=="app":
                with mw._programmatic_scroll():
                    bar.setValue(bar.maximum()-500)
                QApplication.sendEvent(mw, QEvent(QEvent.WindowActivate))
            qtbot.wait(900)
            record()
            print("PROBE",action,len(trace), trace[:12],trace[-2:],flush=True)
    finally:
        bar.valueChanged.disconnect(record)
        bar.rangeChanged.disconnect(record)
        _reset_to_empty_session(mw)
