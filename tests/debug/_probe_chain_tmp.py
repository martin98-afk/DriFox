import importlib
import importlib.util
import os
import sys
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "cocoa"
os.environ["QT_OPENGL"] = "angle"

from PyQt5.QtCore import QObject, QPoint, QPointF, QEvent, QElapsedTimer, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication, QVBoxLayout, QWidget, QStackedWidget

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
    "spkg", ui_path / "__init__.py", submodule_search_locations=[str(ui_path)]
)
pkg = importlib.util.module_from_spec(spec)
sys.modules["spkg"] = pkg
spec.loader.exec_module(pkg)
sc_mod = importlib.import_module("spkg.session_card")

from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
from plugins.qt_frontend.widgets.servo_view import ServoView

WINDOW_TRACE = []


def logf(msg):
    WINDOW_TRACE.append(msg)


class FilterLogger(QObject):
    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.Wheel:
            logf(f"FILTER on {type(obj).__name__}: accepted_in={ev.isAccepted()}")
        return False


w = QWidget()
w.resize(540, 700)
stack = QStackedWidget(w)
lay = QVBoxLayout(w)
lay.setContentsMargins(0, 0, 0, 0)
lay.addWidget(stack)
scr = sc_mod.SubAgentSessionCard(w)
stack.addWidget(scr)
logs = [
    {"type": "ai_response", "content": f"第 {i} 节：" + "这是子代理执行工具得到的中间输出文本内容，用来让正文列表真实撑开并触发换行。" * 4}
    for i in range(25)
]
scr.load("t1", "coder", logs, {"status": "finished"}, None)
w.show()
spin(3500)

area = scr.scroll_area
bar = area.verticalScrollBar()
vp = area.viewport()
flog = FilterLogger()
app.installEventFilter(flog)
vp.installEventFilter(flog)
area.installEventFilter(flog)
cv = scr._message_card.viewer
cv.installEventFilter(flog)

# Now create wheel and use QCoreApplication::notifyInternal2 via QApplication.sendEvent, vs QCoreApplication.notifyInstance().notify
# PyQt5: QCoreApplication.notifyInstance() or QApplication.instance().notify(receiver, event) invokes C++ QCoreApplicationPrivate::notify_internal2?
print("QApplication.instance().notify exists:", hasattr(app, "notify"))


def test_deliver(label, target_widget, local_pt, ang, pix):
    # Try calling C++ QCoreApplicationPrivate notify via QApplication.sendEvent (which runs filters + handler, plus C++ bubbling inside QWidget.event)
    WINDOW_TRACE.clear()
    bar.setValue(500)
    pos_w = target_widget.mapFrom(vp, local_pt)
    ev = QWheelEvent(
        QPointF(pos_w.x(), pos_w.y()),
        QPointF(vp.mapToGlobal(local_pt)),  # globalPos
        QPoint(ang.x(), ang.y()),
        QPoint(pix.x(), pix.y()),
        Qt.NoButton,
        Qt.NoModifier,
        Qt.NoScrollPhase,
        False,
    )
    logf(f"--- start target={type(target_widget).__name__} ---")
    QApplication.sendEvent(target_widget, ev)
    spin(220)
    print(f"{label}: accepted={ev.isAccepted()} bar={bar.value()} (from 500)")
    for m in WINDOW_TRACE:
        print("   ", m)


p = QPoint(vp.width() // 2, vp.height() // 2)
child = vp.childAt(p)
print("mid child:", type(child).__name__)
test_deliver("1A 原样 -> child 正/负120 angle", child, p, QPoint(0, -120), QPoint(0, 0))
test_deliver("1B 原样 -> child pixel -40", child, p, QPoint(0, 0), QPoint(0, -40))

# Test with chat_scroll_area set
scr.chat_scroll_area = area
test_deliver("2A 补 chat_scroll_area -> child angle -120", child, p, QPoint(0, -120), QPoint(0, 0))
test_deliver("2B 补 chat_scroll_area -> child pixel -40", child, p, QPoint(0, 0), QPoint(0, -40))
test_deliver("2C 补 chat_scroll_area -> scroll_area angle -120", area, p, QPoint(0, -120), QPoint(0, 0))
