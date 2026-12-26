import time
import pytest
import os
from PyQt5.QtCore import QEvent, Qt, QObject, QPoint
from PyQt5.QtWidgets import QApplication
from PyQt5.QtTest import QTest
from app.widgets.project_tray import _ProjectMenu
from app.widgets.welcome_fox import WelcomeFox

@pytest.mark.ui
def test_flash(ui_app, qtbot, monkeypatch):
    w = ui_app["chat_window"]
    tm = ui_app["tm"]
    qtbot.waitUntil(lambda: not w._initialization_in_progress, timeout=30000)
    monkeypatch.setattr(w, "_first_run_enabled", False)
    origin = w._current_project
    monkeypatch.setattr(w.history_manager, "get_projects", lambda: ["甲项目", "乙项目", origin])
    w._create_new_session()
    w._show_initial_welcome()
    tm.resize(1220,820)
    qtbot.wait(500)
    tray=w._project_tray
    t=time.monotonic()
    def now(): return round((time.monotonic()-t)*1000,1)
    def rect(o):
        if not o or not o.isVisible(): return "-"
        p=o.mapTo(tm,QPoint(0,0))
        return f"{p.x()},{p.y()}:{o.width()}x{o.height()}"
    def attrs():
        card=w._welcome_card_cache.get(w._window_id)
        viewer = card.viewer if card else None
        return [rect(w),rect(w.chat_scroll_area.viewport()),rect(card),rect(viewer),rect(getattr(viewer,"_icon",None)),rect(w._bottom_input_container), rect(tray),rect(w._welcome_footer),getattr(card,"_welcome_greeting",None)]
    v=w.chat_scroll_area.viewport()
    objects=[w, v, w.input_area, tray, w._bottom_input_container, w._welcome_footer]
    class F(QObject):
        def eventFilter(self,o,e):
            if e.type() in (QEvent.Show,QEvent.Hide,QEvent.Resize,QEvent.Paint,QEvent.Move) and (o in objects or isinstance(o,WelcomeFox)):
                if e.type()==QEvent.Paint and o!=v: return False
                print("[DEBUG-prjt]", step, now(), type(o).__name__,{QEvent.Hide:'Hide',QEvent.Show:'Show',QEvent.Paint:'Paint',QEvent.Move:'Move',QEvent.Resize:'Resize'}[e.type()],*attrs(),flush=True)
            return False
    f=F()
    step="base"
    def shot(i):
        print("[DEBUG-prjt]",step,now(),"frame",i,tm._content_area.updatesEnabled(),*attrs(),flush=True)
        if os.getenv("SNAP"):
            tm.grab().save("/tmp/drifox-project.OHiCIP/"+os.getenv('SNAP')+f"-{step}-{i}.png")
    shot(0)
    QApplication.instance().installEventFilter(f)
    try:
        for i,p in enumerate(["甲项目","乙项目","甲项目","乙项目",origin]):
            step=f"sw{i}"
            if i==1:
                monkeypatch.setattr(type(w),"_welcome_first_schedule_at", time.monotonic()-60)
            if i<3:
                QTest.mouseClick(tray.handle,Qt.LeftButton)
                qtbot.wait(80)
                menu=next(m for m in tray.findChildren(_ProjectMenu) if m.isVisible())
                menu.search.setText(p)
                t=time.monotonic()
                QTest.keyClick(menu.search,Qt.Key_Return)
            else:
                t=time.monotonic()
                tm.enter_new_chat(project=p)
            shot(0)
            for n,ms in enumerate((5,20,45,95,160),1):
                qtbot.wait(ms)
                shot(n)
    finally:
        QApplication.instance().removeEventFilter(f)
