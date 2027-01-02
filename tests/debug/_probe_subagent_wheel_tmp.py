import os
import sys
import time
import importlib
import importlib.util
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "cocoa"
os.environ["QT_OPENGL"] = "angle"

from PyQt5.QtCore import QPoint, QPointF, Qt, QElapsedTimer
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication, QVBoxLayout, QWidget

app = QApplication.instance() or QApplication(sys.argv)
project_root = Path.cwd()
from drifox_zero import distribution

distribution.configure(project_root)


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
from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.servo_view import ServoView
from plugins.qt_frontend.utils import scroll_tuning as st

trace = []


def wrap(cls, name, label):
    orig = getattr(cls, name)

    def inner(self, ev, *args):
        trace.append(f"{label} ENTER d={(ev.angleDelta().y(), ev.pixelDelta().y())} phase={ev.phase()}")
        r = orig(self, ev, *args)
        trace.append(f"{label} EXIT -> {r} accepted={ev.isAccepted()}")
        return r

    setattr(cls, name, inner)


wrap(ServoView, "wheelEvent", "ServoView.wheelEvent")
wrap(CodeWebViewer, "wheelEvent", "CodeWebViewer.wheelEvent")
wrap(MessageCard, "wheelEvent", "MessageCard.wheelEvent")

orig_handle = st._FastWheelFilter.handle_wheel


def handle_wheel(self, ev):
    trace.append(
        f"FastWheel.handle ENTER area={type(self._area).__name__} val={self._area.verticalScrollBar().value()}"
    )
    r = orig_handle(self, ev)
    trace.append(f"FastWheel.handle EXIT -> {r} val={self._area.verticalScrollBar().value()}")
    return r


st._FastWheelFilter.handle_wheel = handle_wheel

orig_route = CodeWebViewer._route_wheel_to_chat_area


def route_outer(self, ev):
    sa = self._chat_scroll_area()
    r = orig_route(self, ev)
    trace.append(
        f"_route_wheel_to_chat_area outer={type(sa).__name__ if sa is not None else None} "
        f"full={self._full_card_height} armed={self._wheel_inner_armed} "
        f"state={self._inner_wheel_state(ev.angleDelta().y() or ev.pixelDelta().y())} -> {r}"
    )
    return r


CodeWebViewer._route_wheel_to_chat_area = route_outer


def make_logs():
    return [
        {"type": "ai_response", "content": f"段落 {i}：" + "这是用来模拟子代理工具执行输出和代码正文的文本，含有一定长度使换行真实发生。" * 4}
        for i in range(20)
    ]


w = QWidget()
w.resize(480, 640)
scr = sc_mod.SubAgentSessionCard(w)
l = QVBoxLayout(w)
l.addWidget(scr)
scr.load("t-1", "coder", make_logs(), {"status": "finished", "tool_call_count": 5}, None)
scr.show()
w.show()
spin(3500)

bar = scr.scroll_area.verticalScrollBar()
mc = scr._message_card
vp = scr.scroll_area.viewport()
wp = getattr(scr.scroll_area, "_drifox_fast_wheel_filter", None)
print("Area filter:", wp is not None, "filter parent is viewport?", wp.parent() is vp, "filter parent:", type(wp.parent()).__name__)
print("Installed on vp?", vp.findChild(type(wp), "") is not None)

# Check childAt map vertically
for yy in range(0, 200, 15):
    print("vp childAt y=", yy, type(vp.childAt(QPoint(vp.width() // 2, yy))).__name__)

for tag, use_chat_attr in (("A) 原样无 chat_scroll_area", False), ("B) 补 chat_scroll_area", True)):
    if use_chat_attr:
        scr.chat_scroll_area = scr.scroll_area
        w.chat_scroll_area = scr.scroll_area
    print(f"\n########## {tag} ##########")
    bar.setValue(bar.maximum() // 2)
    spin(400)
    p_mid = QPoint(vp.width() // 2, vp.height() // 2)
    target_w = vp.childAt(p_mid)
    print("mid childAt:", type(target_w).__name__)

    for name, ang, pix in (
        ("angle down (内文往下看)", QPoint(0, -120), QPoint(0, 0)),
        ("angle up", QPoint(0, 120), QPoint(0, 0)),
        ("pixel down -40", QPoint(0, 0), QPoint(0, -40)),
        ("pixel down -120", QPoint(0, 0), QPoint(0, -120)),
    ):
        bar.setValue(bar.maximum() // 2)
        spin(200)
        before_v = bar.value()
        trace.clear()
        pos = target_w.mapFrom(vp, p_mid)
        ev = QWheelEvent(
            QPointF(pos.x(), pos.y()),
            QPointF(pos.x(), pos.y()),
            ang, pix, Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False,
        )
        QApplication.sendEvent(target_w, ev)
        spin(300)
        print(
            f"-- {name} target={type(target_w).__name__}: outer {before_v} -> {bar.value()}, accepted={ev.isAccepted()}"
        )
        for line in trace:
            print("    ", line)
