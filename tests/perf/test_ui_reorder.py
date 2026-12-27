"""通过真实 Servo 文档的同步布局和 Qt 视口切换测量交互成本。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.widgets.history_first_paint import HistoryFirstPaintGate, capture_chat_frame
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from plugins.qt_frontend.widgets.workbench_start_page import WorkbenchStartPage

pytestmark = pytest.mark.perf


def _report(label, times):
    steady = sorted(times[2:])
    print(f"{label} P50 {median(steady):.3f} ms  P95 {steady[int(len(steady) * 0.95 - 0.01)]:.3f} ms")


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_start_page_actions(qtbot):
    page = WorkbenchStartPage()
    qtbot.addWidget(page)
    page.resize(480, 640)
    page.set_entries([dict(key=f"workbench:{i}", kind="workbench", id=str(i), title=f"工具 {i}") for i in range(120)])
    page.show()
    try:
        qtbot.waitUntil(lambda: page._ready and not page._push_pending, timeout=10000)
        results = []
        page._view.page().runJavaScript(
            """(() => {
                const input = document.getElementById('q');
                const list = document.getElementById('mgrList');
                function sample(action) {
                    const times = [];
                    for (let i=0; i<22; i++) {
                        const t=performance.now();
                        action(i);
                        document.getElementById('app').getBoundingClientRect();
                        times.push(performance.now()-t);
                    }
                    return times;
                }
                input.focus();
                const search = sample(i => {
                    input.value = i%2 ? '工具 ' + (i%10) : '工具';
                    input.dispatchEvent(new Event('input'));
                });
                document.getElementById('manageBtn').click();
                const toggle = sample(() => list.querySelector('.eye').click());
                function pointer(target,type,y) {
                    target.dispatchEvent(new MouseEvent(type,{bubbles:true,clientY:y}));
                }
                const row = list.firstElementChild, top = row.getBoundingClientRect().top;
                pointer(row,'pointerdown',top+5);
                const drag = sample(i => pointer(document,'pointermove',top + (i%2 ? 1 : 455)));
                const atTop = list.firstElementChild.classList.contains('wds-placeholder');
                pointer(document,'pointerup',top+1);
                return [search,toggle,drag,atTop && list.firstElementChild===row && !list.querySelector('.off')];
            })()""",
            results.append,
        )
        qtbot.waitUntil(lambda: bool(results), timeout=20000)
        search, toggle, drag, valid = results[0]
        assert valid
        _report("120 项连续搜索", search)
        _report("120 项隐藏和恢复", toggle)
        _report("跨行往返拖动", drag)
    finally:
        page.hide()
        page._release_view()


def test_restore_ready_chat(qapp, qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    viewport = QWidget()
    qtbot.addWidget(viewport)
    viewport.resize(1250, 720)
    content = QWidget(viewport)
    content.setGeometry(viewport.rect())
    content.setStyleSheet("background:#e8c092")
    viewport.show()
    qapp.processEvents()
    gate = HistoryFirstPaintGate(lambda: viewport, lambda: None, lambda *_: None)
    times = []
    for _ in range(32):
        start = perf_counter()
        frame = capture_chat_frame(viewport)
        assert frame is not None
        gate.transition_to_ready(frame)
        times.append((perf_counter() - start) * 1000)
        assert gate._fading is not None and not gate.is_waiting
        gate.cancel()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        qapp.processEvents()
    _report(f"{viewport.devicePixelRatioF():g}x 驻留会话取图至启动淡出", times)


def test_live_block_diff():
    from plugins.qt_frontend.widgets.render.blocks import BlockRender
    from plugins.qt_frontend.widgets.render.message_render import MessageRender, diff_message

    stable = tuple(BlockRender("text", str(i), "已渲染") for i in range(1500))
    before = MessageRender(stable, ())
    times = []
    for index in range(42):
        pos = len(stable) - 1 if index % 2 else 1
        updated = BlockRender("text", "new", "更新")
        after = MessageRender((*stable[:pos], updated, *stable[pos + 1 :]), ())
        start = perf_counter()
        ops, tools = diff_message(before, after)
        times.append((perf_counter() - start) * 1000)
        assert tools.is_empty and ops.base == pos and ops.delete == 1 and ops.items == (updated,)
    _report("1500 个块的单处更新", times)


def test_large_theme_background(qtbot, tmp_path):
    from PyQt5.QtCore import QEventLoop, QTimer
    from PyQt5.QtGui import QImage

    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    class Host:
        _resolve_theme_image = staticmethod(str)

    host = Host()
    parent = QWidget()
    qtbot.addWidget(parent)
    parent.resize(960, 600)
    parent.show()
    image = QImage(2048, 1200, QImage.Format_ARGB32)
    image.fill(0xFF3366AA)
    dispatch, landed = [], []
    for i in range(12):
        path = str(tmp_path / f"area-{i}.png")
        assert image.save(path)
        start = perf_counter()
        TabManagerWindow._apply_area_bg(host, "sidebar", parent, {"image": path, "opacity": 0.72})
        dispatch.append((perf_counter() - start) * 1000)
        label = host._sidebar_bg_label
        if label.pixmap() is None:
            loop = QEventLoop()
            timer = QTimer(loop)
            timer.timeout.connect(lambda: loop.quit() if label.pixmap() is not None else None)
            timer.start(1)
            QTimer.singleShot(5000, loop.quit)
            loop.exec_()
            timer.stop()
        landed.append((perf_counter() - start) * 1000)
        assert label.pixmap().size() == image.size()
        assert label.pixmap().toImage().pixelColor(20, 20).alpha() == 184
    _report("背景同步派发", dispatch)
    _report("背景就绪", landed)
