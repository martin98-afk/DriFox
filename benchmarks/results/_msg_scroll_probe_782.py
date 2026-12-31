"""Local isolated main-window wheel replay. No pixel capture or access to real sessions."""
import os, sys, time, threading, gc, statistics, collections
from pathlib import Path
root = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(root))
from benchmarks.bench_common import setup_isolation
from benchmarks.bench_scene_fluency import _pump, _long_md, _pct
live = 'off' not in sys.argv
folder = setup_isolation('wheel782',live=live)
os.environ.update(DRIFOX_DATA_DIR=str(folder/'.drifox'),DRIFOX_NO_CODEBUDDY_REFRESH='1',DRIFOX_SERVO_SWEEP='0')
from drifox_zero import configure
configure(root)
from plugins.qt_frontend.utils.render_env import apply_render_env, default_config_path
settings=apply_render_env(default_config_path())
from PyQt5.QtCore import QCoreApplication, Qt, QEventLoop, QTimer, pyqtSignal, QObject, QEvent, QPoint, QPointF
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication
if settings.get('use_open_gles',True): QCoreApplication.setAttribute(Qt.AA_UseOpenGLES)
if settings.get('share_gl_contexts',True): QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
app=QApplication(['wheel-test'])
from plugins.qt_frontend.qt import Theme,setTheme,setFontFamilies
from plugins.foundation.utils.config import Settings
from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow
from plugins.qt_frontend.main_widget import OpenAIChatToolWindow as Chat
from loguru import logger
logger.remove()
config=Settings.get_instance()
from plugins.qt_frontend.utils.theme_manager import theme_manager
from plugins.qt_frontend.utils.theme_mode import reconcile_on_startup
reconcile_on_startup()
setTheme(Theme.LIGHT if theme_manager.is_light_theme() else Theme.DARK)
setFontFamilies([config.llm_font_family.value])
Chat._global_auto_update_checked=True
clock=time.perf_counter
stats=collections.defaultdict(list)
active=False
class Probe(QObject):
    tick=pyqtSignal(float,int)
    def eventFilter(self,obj,ev):
        if active and ev.type()==QEvent.Paint and obj is body:
            y=bar.value()
            cards={}; state=[]; now=clock()
            for c in w.chat_layout.message_widgets():
                top=body.y()+c.y()
                if top>=vp.height() or top+c.height()<=0 or not c.isVisible(): continue
                if not hasattr(c,'role'):
                    state.append('ph');continue
                cards[id(c)]=(top,c.height())
                if c.role=='assistant':
                    v=c.viewer
                    state.append('lazy' if not v else ('ready' if getattr(v,'_is_js_ready',True) else 'cold'))
            if not paints or paints[-1][1]!=y or paints[-1][2]!=cards:
                paints.append((now,y,cards,state))
                if 'trace' in sys.argv and len(paints)<800:
                    r=w.__dict__.get('_viewport_reading_anchor'); vs=w.__dict__.get('_chat_viewport')
                    snap=[(getattr(c,'_message_index',None),c.y()+body.y(),c.height(),int(bool(getattr(c,'_layout_height_pinned',False)))) for c in w.chat_layout.message_widgets() if c.y()+body.y() < vp.height()+100 and c.y()+body.y()+c.height()>-600]
                    stats['snap'].append((len(paints),y,bar.maximum(),body.y(),(vs.top,vs.bottom) if vs else None, (getattr(r[0],'_message_index',None),r[1]) if r else None,snap))
        if active and ev.type()==QEvent.UpdateRequest and obj is tm:
            y=bar.value()
            if not updates or updates[-1][1]!=y: updates.append((clock(),y))
        return False
p=Probe()
if 'trace' in sys.argv or 'anchor' in sys.argv:
    from plugins.qt_frontend.widgets.height_commit_batch import HeightCommitBatch as HB
    cap=HB._capture_anchor
    def capture(self):
        c=cap(self);r=w.__dict__.get('_viewport_reading_anchor')
        if 'anchor' in sys.argv and r and r[0].isVisible() and r[0].parentWidget() is body and w.__dict__.get('_history_wheel_up'):
            c=(r[0],r[0].y()-bar.value())
        if active and 'trace' in sys.argv and len(paints)<800:
            stats['caps'].append((len(paints), None if not c else (getattr(c[0],'_message_index',None),c[1]), None if not r else (getattr(r[0],'_message_index',None),r[1])))
        return c
    HB._capture_anchor=capture
if 'ahead' in sys.argv:
    expand=Chat._expand_history_at_viewport
    def expand_test(self):
        c=self.chat_container
        if not active or not self._has_recent_user_scroll_input(): return expand(self)
        org=c.__dict__.get('_servo_history_frames',None)
        c._servo_history_frames=True
        try:return expand(self)
        finally:c._servo_history_frames=org
    Chat._expand_history_at_viewport=expand_test
tm=TabManagerWindow.create_instance()
tm.complete_construction()
w=Chat(tm)
tm.add_window(w)
tm.setAttribute(Qt.WA_ShowWithoutActivating,True)
tm.showNormal(); tm.resize(1180,760)
_pump(w,1000)
area=w.chat_scroll_area; vp=area.viewport(); bar=area.verticalScrollBar();body=w.chat_container
body.installEventFilter(p); tm.installEventFilter(p)
print('PROBE',app.platformName(),tm.windowHandle().isExposed(), vp.size(),vp.isVisible(),body.autoFillBackground(),flush=True)
assert vp.isVisible() and (not live or tm.windowHandle().isExposed())
def load(kind):
    sm=w.session_manager; session=sm.create_new_session()
    for i in range(80):
        md = f'## Section {i}\n\n'+ 'Continuous scrolling / 渲染、布局与滚动距离。 '*18 +f'\n\n- Entry {i}\n- End'
        if kind=='code': md=_long_md(740)
        if kind=='plain': md='普通消息内容，阅读之前的会话。'*19
        session.messages.extend([{'role':'user','content':f'Question {i}: explain section {i}.'},{'role':'assistant','content':md}])
    sm.set_current_session(session); w._display_current_session()
    _pump(w,2400)
    print('PROBE load',kind,'batch',len(w._message_batch),'layout',w.chat_layout.count(),'ph',len(w._batch_placeholders),'bar',bar.value(),bar.maximum(),'flags',[(k,v) for k,v in vars(body).items() if isinstance(v,bool)],'lazy',len(w._pending_lazy_cards),'viewers',collections.Counter(type(getattr(c,'viewer',None)).__name__ for c in w.chat_layout.message_widgets()),flush=True)
    from plugins.qt_frontend.widgets.servo_view import servo_host_path
    from plugins.qt_frontend.utils.design_tokens import Animations
    f=area._drifox_fast_wheel_filter
    if 'oldanim' in sys.argv:f._smooth_ms=110
    print('PROBE env',servo_host_path(),app.primaryScreen().refreshRate(),vp.size(),Animations.motion_enabled(),f._smooth_ms,[(c.viewer._is_js_ready, c.viewer._image.isNull(), c.viewer.__dict__.get('_error'),c.viewer.__dict__.get('_frame_budget')) for c in w.chat_layout.message_widgets() if getattr(c,'role',None)=='assistant' and c.viewer],flush=True)
    assert bar.maximum()>0 and not w._loading_session
pos=QPointF(vp.rect().center()); gp=QPointF(vp.mapToGlobal(pos.toPoint()))
def summary(samples):
    return [_pct(samples,q) for q in (0.50,0.95,0.99,1.0)]
def replay(angle=False,down=False):
    global active, paints, updates
    hz=16 if angle else 120
    n=hz*4
    paints=[];updates=[];lat=[];work=[];dist=[];gcs=[];stats.clear()
    loop=QEventLoop()
    def send(due,i):
        start=clock(); lat.append((start-due)*1000)
        dy= -1 if down else 1
        wheel=QWheelEvent(pos,gp,QPoint() if angle else QPoint(0,25*dy),QPoint(0,120*dy) if angle else QPoint(),Qt.NoButton,Qt.NoModifier,Qt.NoScrollPhase if angle else Qt.ScrollUpdate,False)
        old=bar.value();app.sendEvent(vp,wheel);dist.append(old-bar.value());work.append((clock()-start)*1000)
        if i==n-1: QTimer.singleShot(30,loop.quit)
    def loggc(phase,info):
        if phase=='start': loggc.t=clock()
        elif hasattr(loggc,'t') and clock()-loggc.t>0.003: gcs.append((info['generation'],round(1000*(clock()-loggc.t),1)))
    p.tick.connect(send)
    def post():
        start=clock()+0.05
        for i in range(n):
            target=start+i/hz
            time.sleep(max(0,target-clock()));p.tick.emit(target,i)
    t=threading.Thread(target=post,daemon=True)
    gc.callbacks.append(loggc);active=True;t.start();loop.exec_();t.join();active=False;gc.callbacks.remove(loggc);p.tick.disconnect(send)
    frames=paints or updates
    gaps=[(b[0]-a[0])*1000 for a,b in zip(frames,frames[1:])]
    print('PROBE','angle' if angle else 'pixel','down' if down else 'up','n',len(lat),'input',summary(lat),'sync',summary(work),'update/paint',len(updates),len(paints),'paintgap',summary(gaps),'>33/50',sum(x>33.4 for x in gaps),sum(x>50 for x in gaps),'dist',sum(dist),'nomoves',dist.count(0),'bar',bar.value(),bar.maximum(),'layout',w.chat_layout.count(),'ph',len(w._batch_placeholders),'gc',gcs[:6],flush=True)
    steps=[];moves=[];states=collections.Counter();missing=0
    for a,b in zip(paints,paints[1:]):
        states.update(b[3]);keys=a[2].keys() & b[2].keys()
        if not keys: missing+=1; continue
        k=max(keys,key=lambda c:min(vp.height(),a[2][c][0]+a[2][c][1])-max(0,a[2][c][0]))
        change=b[2][k][0]-a[2][k][0]
        if change:steps.append(change);moves.append(b[0])
    print('PROBE card',len(steps),'travel',sum(steps),'steps',summary(steps),'opp',sum((v>0)==down for v in steps),'extreme',sorted(steps,key=abs)[-8:],'missing',missing,'states',dict(states),'gaps',summary([(b-a)*1000 for a,b in zip(moves,moves[1:])]),flush=True)
    if 'trace' in sys.argv:
        print('PROBE caps',stats['caps'][:25]);n=0
        for i in range(1,len(stats['snap'])):
            a,b=paints[i-1:i+1]; keys=a[2].keys() & b[2].keys()
            k=max(keys,key=lambda c:min(vp.height(),a[2][c][0]+a[2][c][1])-max(0,a[2][c][0])) if keys else None
            if k and (abs(a[2][k][0]-b[2][k][0])>45 or a[2][k][0]>b[2][k][0]):
                print('PROBE snap',stats['snap'][max(0,i-2):i+2]);n+=1
            if n>1: break
    _pump(w,900)
    assert len(steps)>0
try:
    for kind in (['md','code'] if 'both' in sys.argv else ['code' if 'code' in sys.argv else 'plain' if 'plain' in sys.argv else 'md']):
        for i in range(2 if 'twice' in sys.argv else 1):
            load(kind);replay('angle' in sys.argv)
            if 'return' in sys.argv: replay('angle' in sys.argv,True)
finally:
    tm.cleanup();tm.deleteLater();QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)
