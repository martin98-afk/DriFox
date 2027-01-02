"""真实历史虚拟列表和本地插件页的整格滚轮。使用 Servo 帧和 DOM 滚动回执。"""

import json
from importlib import import_module
from time import perf_counter

import pytest
from PyQt5.QtCore import QPoint, QPointF, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtWidgets import QApplication

from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.widgets.plugin_webview import WebView
from plugins.qt_frontend.widgets.servo_view import servo_host_path

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")]


def _page(scene, qtbot, monkeypatch):
    if scene == "history":
        web = import_module("plugins.history-manager.ui.history_web_page")
        rows = [{"session_id": f"s{i}", "project": "demo", "title": f"历史会话 {i}"} for i in range(1000)]
        monkeypatch.setattr(web, "_api", {"session.history": {"list": lambda *args: rows}}.get)
        monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(lambda: {"layout": "merged"}))
        page = web.HistoryPage(context={"embedded": True})
        qtbot.addWidget(page)
        page.resize(320, 520)
        page.show()
        qtbot.waitUntil(lambda: page._ready, timeout=12000)
        return page, page.view._view, "host"
    page = WebView()
    qtbot.addWidget(page)
    page.resize(320, 520)
    page.show()
    nested = scene == "nested"
    style = "height:400px;overflow:auto" if nested else ""
    items = "".join(f'<div style="height:20px;background:rgb({i},60,70)">Row {i}</div>' for i in range(180))
    with qtbot.waitSignal(page.loadFinished, timeout=10000):
        page.setHtml(f'<!doctype html><body style="margin:0"><main style="{style}">{items}</main></body>')
    return page, page._view, "document.querySelector('main')" if nested else "document.scrollingElement"


def _send(view, angle=-120, *, pixels=0, phase=Qt.NoScrollPhase, modifiers=Qt.NoModifier):
    point = QPointF(100, 210)
    event = QWheelEvent(point, point, QPoint(0, pixels), QPoint(0, angle), Qt.NoButton, modifiers, phase, False)
    QApplication.sendEvent(view, event)
    assert event.isAccepted()


@pytest.mark.parametrize("scene", ["history", "nested", "document"])
def test_web_mouse_notches(qtbot, monkeypatch, scene):
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    page, view, target = _page(scene, qtbot, monkeypatch)

    def js(source):
        result = []
        view.runJavaScript(source, result.append)
        qtbot.waitUntil(lambda: bool(result), timeout=4000)
        return result[0]

    qtbot.waitUntil(lambda: js(f"{target}.scrollHeight > 1400") is True, timeout=5000)
    qtbot.wait(180)
    js(f"window.probeTarget = {target}")
    js("""
        window.motionProbe = {wheels:[], moves:[]};
        document.addEventListener('wheel', e => motionProbe.wheels.push(
            [e.deltaY, e.isTrusted, e.cancelable, performance.now()]), {capture:true, passive:true});
        window.addEventListener('scroll', e => {
            if (e.target === probeTarget || (e.target === document && probeTarget === document.scrollingElement))
                motionProbe.moves.push([probeTarget.scrollTop, performance.now()]);
        }, true);
    """)
    assert js("probeTarget.scrollTop") == 0
    frames = []
    previous = None

    def present():
        nonlocal previous
        image = view._image
        if not image.isNull():
            band = image.copy(20, 160, 200, 100)
            if band != previous:
                frames.append(perf_counter())
                previous = band

    present()
    frames.clear()
    view.framePresented.connect(present)
    try:
        start = perf_counter()
        _send(view)
        qtbot.wait(350)
        first = js("probeTarget.scrollTop")
        initial = len(frames)
        for _ in range(6):
            _send(view)
            qtbot.wait(48)
        qtbot.wait(400)
        final = js("probeTarget.scrollTop")
        data = js("motionProbe")
    finally:
        view.framePresented.disconnect(present)
    print(
        "WEB_NOTCH",
        scene,
        first,
        final,
        initial,
        len(frames),
        [round((t - start) * 1000, 2) for t in frames],
        json.dumps(data),
        flush=True,
    )
    assert first == 40 and final == 280
    assert len(data["wheels"]) == 7 and all(e[1] for e in data["wheels"])
    assert initial > 1 and len(data["moves"]) > 7

    # 原生 wheel 仍然只触发一次。页面自己的取消、直接像素与减少动效不走整格曲线。
    js("window.addEventListener('wheel', e => e.preventDefault(), {once:true, passive:false})")
    _send(view)
    qtbot.wait(250)
    assert js("probeTarget.scrollTop") == final
    _send(view, pixels=-40, phase=Qt.ScrollUpdate)
    qtbot.waitUntil(lambda: js("probeTarget.scrollTop") == final + 40)
    _send(view, pixels=-9, phase=Qt.ScrollMomentum)
    qtbot.waitUntil(lambda: js("probeTarget.scrollTop") == final + 49)
    qtbot.wait(200)
    assert js("probeTarget.scrollTop") == final + 49
    assert js("motionProbe.moves.slice(-2).map(pair => pair[0])") == [final + 40, final + 49]

    # 反向以收到事件时的可见位置为准，不能继续完成先前目标。
    js("document.addEventListener('wheel', () => window.pivot = probeTarget.scrollTop, true)")
    _send(view)
    qtbot.wait(50)
    _send(view, 120)
    qtbot.wait(300)
    assert js("probeTarget.scrollTop === pivot - 40")
    if scene == "nested":
        js("document.body.insertAdjacentHTML('beforeend', '<footer style=height:1200px></footer>')")
        _send(view, -12000)
        qtbot.waitUntil(
            lambda: js("Math.abs(probeTarget.scrollHeight - probeTarget.clientHeight - probeTarget.scrollTop) < 1")
        )
        assert js("window.scrollY") == 0
        _send(view)
        qtbot.waitUntil(lambda: js("window.scrollY") == 40)
        assert not view._wheel_spring.shift and view._wheel_spring.rect.isEmpty()
    else:
        monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: False))
        before, count = js("[probeTarget.scrollTop, motionProbe.moves.length]")
        _send(view)
        qtbot.wait(250)
        assert js("[probeTarget.scrollTop, motionProbe.moves.length]") == [before + 40, count + 1]

    wheels = js("motionProbe.wheels.length")
    with qtbot.waitSignal(view.controlWheel, timeout=2000):
        _send(view, modifiers=Qt.ControlModifier)
    assert js("motionProbe.wheels.length") == wheels
