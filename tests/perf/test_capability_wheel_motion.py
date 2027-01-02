"""真实能力管理页通过 Qt 和 Servo 接收滚轮，只有目录内容使用合成数据。"""

from importlib import import_module
from time import perf_counter

import pytest
from PyQt5.QtCore import QPoint, QPointF, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication

from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.widgets.servo_view import servo_host_path

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")]


def _evaluate(qtbot, view):
    def js(source):
        out = []
        view.runJavaScript(source, out.append)
        qtbot.waitUntil(lambda: bool(out), timeout=5000)
        return out[0]

    return js


@pytest.mark.parametrize("tab", ["tools", "skills", "mcp"])
def test_capability_wheel(qtbot, monkeypatch, tab):
    page = import_module("plugins.capability-manager.ui.page").CapabilityPage
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    body = "本地测试内容\n" * 100
    items = [
        dict(key=f"item:test:{tab}:{i}", label=f"{tab} {i}", name=f"{tab} {i}", checked=True, mode="off", detail=body)
        for i in range(80)
    ]
    if tab == "tools":
        items[0]["help"] = body * 4
    monkeypatch.setattr(page, "payload", lambda self, name: {"groups": [dict(label=name, items=items)]})
    monkeypatch.setattr(page, "_ensure_skills", lambda *args: [])
    monkeypatch.setattr(page, "_skill_detail", lambda self, name: dict(skill_md="SKILL.md", text=body))
    panel = page()
    panel._current_tab = tab
    qtbot.addWidget(panel)
    panel.resize(900, 640)
    panel.show()
    qtbot.waitUntil(lambda: not panel._loading, timeout=15000)
    view = panel._view

    js = _evaluate(qtbot, view)

    qtbot.waitUntil(lambda: js("document.querySelector('.ca-list')?.scrollHeight > 1200") is True)
    qtbot.wait(200)
    js("""
        window.listNode = document.querySelector('.ca-list');
        window.traceWheel = {input:[], moves:[]};
        document.addEventListener('wheel', e => traceWheel.input.push(
            [e.deltaY, e.isTrusted, listNode.scrollTop, listNode.contains(e.target)]), {capture:true, passive:true});
        listNode.addEventListener('scroll', () => traceWheel.moves.push(listNode.scrollTop));
    """)

    def center(target):
        return QPointF(
            *js(f"(() => {{const r={target}.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]}})()")
        )

    point = center("listNode")

    def wheel(angle=-120, pos=point):
        event = QWheelEvent(pos, pos, QPoint(), QPoint(0, angle), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
        QApplication.sendEvent(view, event)
        assert event.isAccepted()

    frames = []
    previous = None

    def present():
        nonlocal previous
        image = view._image
        if not image.isNull():
            band = image.copy(int(point.x()) - 100, int(point.y()) - 60, 200, 120)
            if band != previous:
                frames.append(round((perf_counter() - start) * 1000, 1))
                previous = band

    start = perf_counter()
    present()
    frames.clear()
    view.framePresented.connect(present)
    try:
        start = perf_counter()
        wheel()
        qtbot.wait(350)
        first = js("listNode.scrollTop")
        count = len(frames)
        for _ in range(6):
            wheel()
            qtbot.wait(48)
        qtbot.wait(400)
        final = js("listNode.scrollTop")
        trace = js("traceWheel")
    finally:
        view.framePresented.disconnect(present)

    wheel()
    qtbot.wait(50)
    wheel(120)
    qtbot.wait(350)
    pivot, reverse = js("[traceWheel.input.at(-1)[2],listNode.scrollTop]")
    wheel(12000)
    qtbot.wait(400)
    wheel(120)
    shifts = []
    for _ in range(60):
        qtbot.wait(10)
        shifts.append(abs(getattr(getattr(view, "_wheel_spring", None), "shift", 0)))
    offsets = js(
        "[listNode.scrollTop,listNode.parentNode.scrollTop,document.querySelector('.ca-main').scrollTop,scrollY]"
    )
    print(
        "CAP_WHEEL",
        tab,
        first,
        final,
        count,
        len(frames),
        frames,
        trace,
        pivot,
        reverse,
        max(shifts),
        shifts[-1],
        offsets,
        flush=True,
    )

    if tab != "mcp":
        js("document.querySelector('.ca-name').click()")
        selector = ".ca-doc" if tab == "skills" else ".ca-dbody"
        qtbot.waitUntil(lambda: js(f"document.querySelector('{selector}')?.scrollHeight > 800") is True)
        js(f"window.detailsNode = document.querySelector('{selector}')")
        js("window.detailMoves=[];detailsNode.addEventListener('scroll',()=>detailMoves.push(detailsNode.scrollTop))")
        wheel(pos=center("detailsNode"))
        qtbot.wait(350)
        detail = js("[detailsNode.scrollTop, listNode.scrollTop, scrollY, detailMoves]")
        print("DETAIL_WHEEL", tab, detail, flush=True)
        assert detail[:3] == [40, 0, 0] and len(detail[3]) > 1

    assert offsets == [0, 0, 0, 0]
    assert first == 40 and final == 280 and reverse == pivot - 40
    assert len(trace["input"]) == 7 and all(e[1] and e[3] for e in trace["input"])
    assert count > 1 and len(trace["moves"]) > 7
    assert max(shifts) > 0 and shifts[-1] == 0


def test_settings_wheel_owner(qtbot, monkeypatch):
    from PyQt5.QtWidgets import QScrollArea

    from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    rows = [dict(type="switch", key=f"flag{i}", label=f"测试项 {i}") for i in range(32)]
    page = SettingsWebPage({"sections": [{"rows": rows}]}, values_provider=dict, writers={})
    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(840, 460)
    area.setWidgetResizable(True)
    area.setWidget(page)
    area.show()
    qtbot.waitUntil(lambda: bool(page._committed_height and not page._loading), timeout=15000)
    view = page._view
    bar = area.verticalScrollBar()

    js = _evaluate(qtbot, view)

    def roll(angle=-120):
        pos = QPointF(120, 175)
        event = QWheelEvent(pos, pos, QPoint(), QPoint(0, angle), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
        QApplication.sendEvent(view, event)
        qtbot.wait(400)

    qtbot.waitUntil(lambda: bar.maximum() > 200)
    qtbot.wait(240)
    js("""
        window.stats = {wheels:0, moves:[]};
        window.addEventListener('wheel', () => stats.wheels++, {passive:true});
        window.addEventListener('scroll', () => stats.moves.push(scrollY));
    """)
    values = []
    bar.valueChanged.connect(values.append)
    roll()
    print("OUTER_WHEEL", values, js("stats"), flush=True)
    assert len(values) > 1 and bar.value() > 0 and js("stats.wheels") == 0
    roll(120)
    assert bar.value() == 0
    page.set_viewport_scroll(True)
    qtbot.waitUntil(lambda: page._inner_scroll and bar.maximum() == 0)
    qtbot.wait(300)
    values.clear()
    roll()
    data = js("stats")
    print("INNER_WHEEL", values, data, flush=True)
    assert not values and data["wheels"] == 1 and js("scrollY") == 40
    assert len(data["moves"]) > 1


@pytest.mark.parametrize("scene", ["picker", "review", "tasks"])
def test_direct_document(qtbot, monkeypatch, tmp_path, scene):
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    if scene == "picker":
        from plugins.qt_frontend.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

        monkeypatch.setattr(
            "plugins.model_backend.core.modelmeta.model_capabilities.resolve_capabilities_for_model",
            lambda *args: {},
        )
        card = ModelSelectorCardContent()
        qtbot.addWidget(card)
        card.resize(562, 450)
        card.set_providers_data([("A", [f"model-{i}" for i in range(200)], True)], "A", "model-0")
        card.show()
        qtbot.waitUntil(lambda: card._ready and card._web_height > 0, timeout=10000)
        view, selector = card._view, "#list"
    elif scene == "review":
        from plugins.qt_frontend.utils.diff_html import DiffHtmlGenerator
        from plugins.qt_frontend.widgets.diff_review_tab import DiffReviewView

        view, selector = DiffReviewView(None, tmp_path), "#diff-scroll"
        qtbot.addWidget(view)
        view.resize(700, 450)
        view.show()
        diff = "--- a/a.py\n+++ b/a.py\n@@ -1,100 +1,100 @@\n" + "-old\n+new\n" * 100
        view.load_report(DiffHtmlGenerator.generate_html_report(diff))
    else:
        from types import SimpleNamespace

        from plugins.terminal.ui import page

        tasks = [dict(id=str(i), command=f"example {i}", elapsed=0, status="done") for i in range(60)]
        monkeypatch.setattr(page.manager, "snapshot", lambda _: tasks)
        group = SimpleNamespace(task_panel=None, window_id="test")
        view, bridge = page.make_task_center(group, {"background": "#181d22"})
        group.task_panel = view
        qtbot.addWidget(view)
        view.resize(600, 450)
        view.show()
        selector = "#grid"

    js = _evaluate(qtbot, view)

    qtbot.waitUntil(lambda: js(f"document.querySelector('{selector}')?.scrollHeight > 850") is True, timeout=10000)
    qtbot.wait(350)
    js(f"window.scroller = document.querySelector('{selector}')")
    js("window.stepsSeen=[];scroller.addEventListener('scroll',()=>stepsSeen.push(scroller.scrollTop))")
    before = js("scroller.scrollTop")
    pos = QPointF(*js("(()=>{const r=scroller.getBoundingClientRect();return [r.x+r.width/3,r.y+r.height/2]})()"))
    event = QWheelEvent(pos, pos, QPoint(), QPoint(0, -120), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    QApplication.sendEvent(view, event)
    qtbot.wait(350)
    moves = js("stepsSeen")
    print("DIRECT_WHEEL", scene, before, moves, flush=True)
    assert len(moves) > 1 and moves[-1] == before + 40
