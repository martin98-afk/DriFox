from importlib import import_module
from time import perf_counter
from PyQt5.QtCore import QPoint, Qt, QEvent, QObject
from PyQt5.QtGui import QWheelEvent
from plugins.qt_frontend.utils.motion import Animations
from tests.plugins.test_history_web_switcher import _reader
import os

def test_probe(qapp, qtbot, monkeypatch):
    assert qapp.platformName() == 'offscreen'
    monkeypatch.setattr(Animations, 'motion_enabled', staticmethod(lambda: True))
    web = import_module('plugins.history-manager.ui.history_web_page')
    records = [{'session_id': f's{i}', 'project': '示例', 'title': f'会话 {i}'} for i in range(60)]
    monkeypatch.setattr(web, '_api', {'session.history': {'list': lambda *a: list(records)}}.get)
    monkeypatch.setattr(web.HistoryPage, '_load_preferences', staticmethod(lambda: {'layout':'merged'}))
    monkeypatch.setattr(web.HistoryPage, '_runtime_states', staticmethod(lambda *a: {'s2':'thinking','s6':'question','s57':'streaming'}))
    page = web.HistoryPage(context={'embedded':True})
    qtbot.addWidget(page)
    page.resize(300,540)
    page.show()
    js = _reader(page,qtbot)
    o = page._run_state_overlay
    qtbot.waitUntil(lambda: page._ready and len(o._items) >= 2,timeout=10000)
    v = page.view.focusProxy()
    s = v._wheel_spring
    pos = v.rect().center()
    def wheel(dy,phase=Qt.ScrollUpdate,mouse=False):
        pixel,angle = (QPoint(),QPoint(0,dy)) if mouse else (QPoint(0,dy),QPoint())
        qapp.sendEvent(v,QWheelEvent(pos,v.mapToGlobal(pos),pixel,angle,Qt.NoButton,Qt.NoModifier,phase,False))
    def state():
        return js("[pulling, host.className, runStateOverlaySig, runStateScrollEpoch, host.scrollTop, host.scrollHeight, runStateOverlayActive]")
    if os.getenv('BOTTOM'):
        js('host.scrollTop=host.scrollHeight')
    qtbot.wait(350)
    print('start', state(),o._items, v._image.size(), v._image.devicePixelRatioF(), page.devicePixelRatioF())
    r = next(r for kind,r in o._items if kind=='running' and r.height()==14).toAlignedRect()
    def backing():
        return page.screen().grabWindow(int(page.winId())).toImage()
    def stats(im):
        if im.isNull(): return 'null'
        d=im.devicePixelRatioF()
        x=round(r.left()*d)
        ys=range(max(0,round((r.top()-44)*d)),min(im.height(), round((r.bottom()+45)*d)))
        rows=[]
        for y in ys:
            if any(im.pixel(a,y)!=im.pixel(x-round(4*d),y) for a in range(x,x+round(r.width()*d))): rows.append(y-round(r.top()*d))
        return str([(k,j) for k,j in zip([y for y in rows if y-1 not in rows],[y for y in rows if y+1 not in rows])])
    print('before backing/grab/img',stats(backing()),stats(page.grab().toImage()),stats(v._image))
    trace=[]
    t0=perf_counter()
    def sample(tag):
        trace.append((round((perf_counter()-t0)*1000),tag,s.shift,len(o._items), stats(backing()), stats(v._image)))
    class Events(QObject):
        def eventFilter(self,obj,ev):
            if ev.type()==QEvent.UpdateRequest: sample('paint')
            return False
    f=Events()
    page.installEventFilter(f)
    orig_items=o.set_items
    def items(*a,**kw):
        orig_items(*a,**kw)
        sample('apply')
    monkeypatch.setattr(o,'set_items',items)
    orig_receive=s.receive
    def receive(text):
        orig_receive(text)
        sample('edge')
    monkeypatch.setattr(s,'receive',receive)
    dy=-180 if os.getenv('BOTTOM') else 180
    for i in range(2):
        wheel(dy)
        qtbot.waitUntil(lambda: abs(s.shift)>=10,timeout=1000)
        qtbot.wait(40)
        sample('pulled')
        print('at pull',state(),s.rect,stats(page.grab().toImage()))
        wheel(0,Qt.ScrollEnd)
        qtbot.waitUntil(lambda: not s.shift)
        qtbot.wait(100)
        sample('rest')
        print('end',state())
    page.removeEventFilter(f)
    for row in trace: print(*row)
