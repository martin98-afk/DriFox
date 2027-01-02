"""从 Bot 的两个真实窗格向 Servo 发送 Qt 输入，核对帧、滑块和滚动位置。"""

import json
from time import perf_counter

import pytest
from PyQt5.QtCore import QEvent, QPointF, QPoint, Qt
from PyQt5.QtGui import QMouseEvent, QWheelEvent

from plugins.qt_frontend.utils.motion import Animations
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_bot_continuity import _exchange
from tests.plugins.test_system_bot import bot, evaluate, wait_web  # noqa: F401

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")]


@pytest.mark.parametrize("scene", ["list", "chat", "settings", "nested"])
def test_bot_notches(scene, bot, qtbot, qapp, monkeypatch, tmp_path):
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    c = bot.controller()
    a = c.current
    if scene != "chat":
        c.data["bots"].extend(bot.store.new_bot("Test " + str(i)) for i in range(32))
    else:
        a["chat"] = [
            bot.store.line(a["name"], "History " + str(i) + " sample message", botId=a["id"]) for i in range(70)
        ]
    pane = bot.webview.Sidebar() if scene == "list" else bot.webview.Chat()
    qtbot.addWidget(pane)
    pane.resize(310 if scene == "list" else 960, 555)
    pane.show()
    wait_web(qtbot, pane)
    view = pane.view._view

    def js(s):
        return evaluate(qtbot, pane, s)

    if scene in ("settings", "nested"):
        js("root.getElementById('bot-settings-item').click();return true")
        qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('dialog[open] [data-page=bots]')")))
        js("root.querySelector('.bt-settings-item[data-page=bots]').click();return true")
        qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('.bt-settings-scroll select')")))
        js("window.outer=root.querySelector('.bt-settings-scroll');window.n=outer;return true")
        if scene == "nested":
            js("""window.n=document.createElement('div');n.style.cssText='height:180px;flex:none;overflow:auto';
   for(let i=0;i<80;i++){const item=document.createElement('div');item.textContent='Option '+i;n.append(item)}
   outer.prepend(n);outer.scrollTop=0;return true""")
    else:
        js(f"window.n=root.getElementById('{scene}');return true")
    qtbot.wait(500)
    left, top, right, bottom, start_y = js("""const r=n.getBoundingClientRect();
 window.probe={input:[],moves:[]};
 root.addEventListener('wheel',e=>probe.input.push([performance.now(),e.deltaY,n.scrollTop,e.isTrusted]),true);
 n.addEventListener('scroll',()=>probe.moves.push([performance.now(),n.scrollTop]));
 return [r.left,r.top,r.right,r.bottom,n.scrollTop]""")
    pt = QPointF((left + right) / 2, (top + bottom) / 2)
    direction = -1 if scene == "chat" else 1

    def wheel(sign=1, pixel=0):
        event = QWheelEvent(
            pt,
            pt,
            QPoint(0, -pixel),
            QPoint(0, -120 * direction * sign),
            Qt.NoButton,
            Qt.NoModifier,
            Qt.ScrollUpdate if pixel else Qt.NoScrollPhase,
            False,
        )
        qapp.sendEvent(view, event)
        assert event.isAccepted()

    def mouse(pos, kind=QEvent.MouseMove, buttons=Qt.NoButton):
        qapp.sendEvent(
            view,
            QMouseEvent(kind, pos, Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton, buttons, Qt.NoModifier),
        )

    mouse(pt)
    qtbot.wait(300)
    ratio = view.devicePixelRatioF()
    frames = []
    previous = None

    def present():
        nonlocal previous
        band = view._image.copy(
            round((left + 12) * ratio),
            round((top + 10) * ratio),
            round((right - left - 30) * ratio),
            round((bottom - top - 20) * ratio),
        )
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
        first = js("return n.scrollTop")
        count = len(frames)
        for _ in range(6):
            wheel()
            qtbot.wait(48)
        qtbot.wait(400)
        final = js("return n.scrollTop")
    finally:
        view.framePresented.disconnect(present)
    motion = js("return probe")
    wheel()
    qtbot.wait(55)
    wheel(-1)
    qtbot.wait(320)
    pivot, reverse = js("return [probe.input.at(-1)[2],n.scrollTop]")
    js("probe.moves=[];return true")
    wheel(pixel=17)
    qtbot.wait(240)
    after, pixels = js("return [n.scrollTop,probe.moves]")
    view._image.save(str(tmp_path / f"{scene}.png"))
    x = round((right - 5) * ratio)
    thumb = [
        i / ratio
        for i in range(round(top * ratio), round(bottom * ratio))
        if view._image.pixelColor(x, i).name() == "#777f8b"
    ]
    if thumb:
        pos = QPointF(right - 5, thumb[len(thumb) // 2])
        mouse(pos)
        qtbot.wait(60)
        mouse(pos, QEvent.MouseButtonPress, Qt.LeftButton)
        qtbot.wait(40)
        pos += QPointF(0, direction * 32)
        mouse(pos, buttons=Qt.LeftButton)
        qtbot.wait(70)
        mouse(pos, QEvent.MouseButtonRelease)
        qtbot.wait(220)
    drag = js("return n.scrollTop")
    extra = {}
    if scene == "nested":
        extra["outer"] = js("n.scrollTop=n.scrollHeight;return outer.scrollTop")
        qtbot.wait(220)
        wheel()
        qtbot.wait(320)
        extra["handoff"] = js("return outer.scrollTop")
    if scene == "list":
        js("n.scrollTop=0;return true")
        qtbot.wait(260)
        mouse(pt)
        wheel(-1)
        shifts = []
        for _ in range(65):
            qtbot.wait(10)
            shifts.append(abs(getattr(getattr(view, "_wheel_spring", None), "shift", 0)))
        extra["spring"] = shifts
    print(
        "BOT_WHEEL",
        json.dumps(
            dict(
                scene=scene,
                start=start_y,
                first=first,
                final=final,
                count=count,
                frames=frames,
                motion=motion,
                pivot=pivot,
                reverse=reverse,
                after=after,
                pixels=pixels,
                thumb=thumb,
                drag=drag,
                extra=extra,
            )
        ),
        flush=True,
    )
    assert abs(first - start_y - direction * 40) < 1 and abs(final - start_y - direction * 280) < 1
    assert count > 1 and len(frames) > 7 and len(motion["moves"]) > 7
    # Under load Servo can coalesce adjacent notches into a single trusted wheel.
    assert sum(e[1] for e in motion["input"]) == 280 * direction and all(e[3] for e in motion["input"])
    assert abs(reverse - pivot + direction * 40) < 1
    assert abs(after - reverse - 17) < 1 and len(pixels) == 1
    assert thumb and (drag - after) * direction > 40
    if scene == "nested":
        assert extra == {"outer": 0, "handoff": 40}
    if scene == "list":
        assert max(shifts) > 0 and shifts[-1] == 0


def test_bot_notch_across_page(bot, qtbot, qapp, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: True))
    c = bot.controller()
    for i in range(75):
        _exchange(c, f"Entry {i}", "Reply")
    p = bot.webview.Chat()
    qtbot.addWidget(p)
    p.resize(940, 720)
    p.show()
    wait_web(qtbot, p)

    def js(s):
        return evaluate(qtbot, p, "const n=root.getElementById('chat');" + s)

    qtbot.waitUntil(lambda: bool(js("return !!root.querySelector('#dri-earlier') && n.scrollTop>100")))
    qtbot.wait(1200)
    pt = QPointF(454, 300)

    def wheel(angle=120, pixel=0, phase=Qt.NoScrollPhase):
        qapp.sendEvent(
            p.view._view,
            QWheelEvent(pt, pt, QPoint(0, pixel), QPoint(0, angle), Qt.NoButton, Qt.NoModifier, phase, False),
        )
        qtbot.wait(350)

    js("""n.scrollTop=80;window.rec=[];window.anchor=n.querySelector("[data-line-id]");root.addEventListener('scroll',e=>{
 if(e.target!==n)return;
 let first=n.querySelector('[data-line-id]');const before=first.getBoundingClientRect().top,top=n.scrollTop;
  n.addEventListener('scroll',()=>rec.push([top,n.scrollTop,first.dataset.lineId,before,first.getBoundingClientRect().top]),{once:true});
 },true);return true""")
    qtbot.wait(350)
    wheel()
    qtbot.wait(1200)
    data = js("return rec")
    print("anchor", js("return n.scrollTop"), data, flush=True)
    assert js("return !!root.querySelector('#dri-later')")
    assert any(abs(b - a) > 100 and abs(y - z) < 1 for a, b, _, y, z in data)
    final = js("return anchor.getBoundingClientRect().top")
    print("actual displacement", final - data[0][3], flush=True)
    assert abs(final - data[0][3] - 40) < 1
    y = js("n.addEventListener('wheel',e=>e.preventDefault(),{once:true,passive:false});return n.scrollTop")
    wheel()
    assert js("return n.scrollTop") == y
    wheel(0, -9, Qt.ScrollMomentum)
    print("prevented, momentum", y, js("return n.scrollTop"), flush=True)
    assert abs(js("return n.scrollTop") - y - 9) < 1
    js("root.querySelector('.pi-bot-to-bottom .bt-news-jump').click();return true")
    qtbot.wait(400)
    assert js("return !root.querySelector('#dri-later') && Math.abs(n.scrollHeight-n.clientHeight-n.scrollTop)<1")
