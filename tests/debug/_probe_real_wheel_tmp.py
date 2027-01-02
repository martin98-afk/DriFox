import ctypes
import importlib
import importlib.util
import os
import sys
import time
from pathlib import Path
from ctypes import Structure, c_double

os.environ["QT_QPA_PLATFORM"] = "cocoa"
os.environ["QT_OPENGL"] = "angle"

from PyQt5.QtCore import QPoint, QPointF, QEvent, QElapsedTimer, Qt
from PyQt5.QtGui import QCursor, QWheelEvent
from PyQt5.QtWidgets import QApplication, QVBoxLayout, QWidget, QScrollArea, QStackedWidget

app = QApplication.instance() or QApplication(sys.argv)
project_root = Path.cwd()
from drifox_zero import distribution

distribution.configure(project_root)

cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")


class CGPoint_s(Structure):
    _fields_ = [("x", c_double), ("y", c_double)]


cg.CGEventCreate.restype = ctypes.c_void_p
cg.CGEventCreate.argtypes = [ctypes.c_void_p]
cg.CGEventCreateScrollWheelEvent.restype = ctypes.c_void_p
cg.CGEventCreateScrollWheelEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int32]
cg.CGEventCreateScrollWheelEvent2.restype = ctypes.c_void_p
# We use CGEventCreateScrollWheelEvent and create position event at same point
cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
cg.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, CGPoint_s, ctypes.c_uint32]
cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
cg.CGEventSetLocation.argtypes = [ctypes.c_void_p, CGPoint_s]
cg.CGEventSetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int64]
cf.CFRelease.argtypes = [ctypes.c_void_p]


def wheel_native(screen_pos, delta, unit="pixel"):
    """Post a real macOS scroll wheel event at screen_pos via CoreGraphics.
    unit='pixel' uses continuous scroll (pixelDelta filled); unit='line' uses wheel notch."""
    p = CGPoint_s(screen_pos.x(), screen_pos.y())
    u = 0 if unit == "pixel" else 1  # kCGScrollEventUnitPixel=0, kCGScrollEventUnitLine=1
    ev = cg.CGEventCreateScrollWheelEvent(None, u, 1, int(delta))
    cg.CGEventSetLocation(ctypes.c_void_p(ev), p)
    cg.CGEventPost(0, ctypes.c_void_p(ev))  # kCGHIDEventTap = 0
    cf.CFRelease(ctypes.c_void_p(ev))


class AppFilter:
    """Qt event filter installed on QApplication to record every wheel event delivered by Qt itself."""

    def __init__(self):
        from PyQt5.QtCore import QObject

        self.receiver = QObject()
        log = []

        class F(QObject):
            def eventFilter(self, obj, ev):
                if ev.type() == QEvent.Type.Wheel:
                    log.append(
                        f"AppFilt -> {type(obj).__name__} pos=({ev.pos().x()},{ev.pos().y()}) ang={ev.angleDelta().y()} pix={ev.pixelDelta().y()} phase={ev.phase()}"
                    )
                return False

        self.f = F()
        app.installEventFilter(self.f)
        self.log = log


def spin(ms=100):
    t = QElapsedTimer()
    t.start()
    while t.elapsed() < ms:
        app.processEvents()
        time.sleep(0.003)


ui_path = project_root / "plugins" / "system-subagent" / "ui"
spec = importlib.util.spec_from_file_location(
    "subagent_probe_pkg", ui_path / "__init__.py", submodule_search_locations=[str(ui_path)]
)
pkg = importlib.util.module_from_spec(spec)
sys.modules["subagent_probe_pkg"] = pkg
spec.loader.exec_module(pkg)
sc_mod = importlib.import_module("subagent_probe_pkg.session_card")

from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
from plugins.qt_frontend.widgets.servo_view import ServoView
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.utils.scroll_tuning import install_fast_wheel

captured = []


def wrap(cls, name, tag):
    orig = getattr(cls, name)

    def inner(self, ev):
        ang, pix = ev.angleDelta().y(), ev.pixelDelta().y()
        pos_global = QCursor.pos()
        captured.append(f"{tag}(ang={ang},pix={pix})")
        orig(self, ev)
        captured.append(f"END {tag} -> accepted={ev.isAccepted()} outer_value={sc_ref[0].scroll_area.verticalScrollBar().value()}")

    setattr(cls, name, inner)


wrap(ServoView, "wheelEvent", "ServoView")
wrap(CodeWebViewer, "wheelEvent", "CodeWebViewer")
wrap(MessageCard, "wheelEvent", "MessageCard")

# Record inner wheel / scrollTop in Servo via JS to know if DOM scrolled
sc_ref = []


class HostWin(QWidget):
    def __init__(self, with_chat_attr=False):
        super().__init__()
        self.resize(520, 680)
        self.scr = sc_mod.SubAgentSessionCard(self)
        if with_chat_attr:
            self.chat_scroll_area = self.scr.scroll_area
            self.scr.chat_scroll_area = self.scr.scroll_area
        stack = QStackedWidget(self)
        l = QVBoxLayout(self)
        l.setContentsMargins(0, 0, 0, 0)
        l.addWidget(stack)
        stack.addWidget(self.scr)
        scr = self.scr
        sc_ref.append(scr)

        # Also install an event filter on content_viewport to catch wheel bubbling
        vp = scr.scroll_area.viewport()

        from PyQt5.QtCore import QObject

        class Catch(QObject):
            def eventFilter(self, o, e):
                if e.type() == QEvent.Type.Wheel:
                    captured.append(
                        f"BUBBLE catch on {type(o).__name__} ang={e.angleDelta().y()} pix={e.pixelDelta().y()} (accepted={e.isAccepted()})"
                    )
                return False

        self._c = Catch()
        vp.installEventFilter(self._c)


win = HostWin(with_chat_attr=False)
logs = [
    {"type": "ai_response", "content": f"第 {i} 节：" + "这是子代理执行工具得到的中间输出文本内容，用来让正文列表真实撑开并触发换行。" * 4}
    for i in range(25)
]
win.scr.load("t1", "coder", logs, {"status": "finished"}, None)
win.resize(560, 700)
win.scr.setMinimumSize(540, 680)
win.show()
win.activateWindow()
win.raise_()
# Force move mouse naturally first
cur = win.mapToGlobal(QPoint(260, 340))
cgs_pt = CGPoint_s(cur.x(), cur.y())
cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
mv = cg.CGEventCreateMouseEvent(None, 5, cgs_pt, 0)
cg.CGEventPost(0, mv)
cf.CFRelease(mv)
spin(3500)

bar = win.scr.scroll_area.verticalScrollBar()
vp = win.scroll_vp = win.scr.scroll_area.viewport()
print("outer max:", bar.maximum(), "viewport size:", vp.width(), vp.height())

af = AppFilter()


def run_case(label, global_pt, unit, delta):
    # position cursor via real CGMouseEvent move
    p = CGPoint_s(global_pt.x(), global_pt.y())
    m = cg.CGEventCreateMouseEvent(None, 5, p, 0)
    cg.CGEventPost(0, ctypes.c_void_p(m))
    cf.CFRelease(m)
    spin(120)
    bar.setValue(bar.maximum() // 2)
    spin(200)
    before = bar.value()
    local = vp.mapFromGlobal(global_pt)
    under = vp.childAt(local)
    af.log.clear()
    captured.clear()
    wheel_native(global_pt, delta, unit)
    spin(250)
    after = bar.value()
    print(f"[{label}] pt_local={local} childAt={type(under).__name__ if under else None} {unit}={delta}: scroll {before} -> {after} (delta={after-before})")
    for l in af.log[:6]:
        print("   AppLog:", l)
    for l in captured:
        print("   Trace:", l)


import inspect
run_case_dir = QPoint(50, 0)
# Screen dimension: mac top menu bar offset, use widget global top-left + local point
origin = win.mapToGlobal(QPoint(0, 0))
print("win global origin:", origin)

p1 = origin + QPoint(260, 340)  # mid of card
run_case("卡中间位置 - 向下看(line -3)", p1, "line", -3)
run_case("卡中间位置 - 向下看(pixel -120), 无 chat_area", p1, "pixel", -120)

# Now with chat_scroll_area set on scr and win
win.chat_scroll_area = win.scr.scroll_area
win.scr.chat_scroll_area = win.scr.scroll_area
run_case("补 chat_scroll_area - line -3", p1, "line", -3)
run_case("补 chat_scroll_area - pixel -40", p1, "pixel", -40)
run_case("补 chat_scroll_area - pixel -120 (看是否恰好要走 smooth)", p1, "pixel", -120)

# Now simulate point at right edge over scrollbar (vs not)
p_right = origin + QPoint(vp.mapTo(vp.x(), 0) if False else (vp.x() + vp.width() - 8), 340)
p_scrollbar = origin + QPoint(vp.x() + vp.width() + 2, 340)
run_case("右侧滚动条位置(-3 line)", p_scrollbar, "line", -3)
