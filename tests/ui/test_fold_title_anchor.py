"""真实鼠标点击末卡嵌套标题，逐帧比较视口、滚动值与实际画面。"""

import json
import time
from PyQt5.QtCore import QEvent, QObject, QPoint, Qt, QTimer, QRect
import pytest
from tests.perf.conftest import compact_output_plugin  # noqa: F401
from tests.ui.test_history_first_paint import _reset_to_empty_session


@pytest.mark.ui
@pytest.mark.parametrize("mode", ["tail", "middle", "original", "tool", "delayed", "gap"])
def test_mouse(ui_app, qtbot, compact_output_plugin, mode, monkeypatch):  # noqa: F811
    settings = compact_output_plugin.get_settings_cards()[0].widget_class()
    qtbot.addWidget(settings)
    settings._choices["original" if mode == "original" else "focus-summary"].click()
    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(mw)
    area = mw.chat_scroll_area
    vp = area.viewport()
    bar = area.verticalScrollBar()
    prev = mw._append_assistant_message()
    qtbot.waitUntil(lambda: bool(prev.viewer and prev.viewer._is_js_ready))
    prev.start_streaming_anim()
    prev.append_text("前文。\n\n" * 70, output_phase="final")
    prev.finish_streaming()
    qtbot.waitUntil(lambda: bar.maximum() > 500)
    card = mw._append_assistant_message()
    qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready))
    card.start_streaming_anim()
    n = 1 if mode == "original" else 52
    ix = n - 2 if mode in ("tail", "tool", "delayed", "gap") else 0
    for i in range(n):
        card.append_tool_result(
            tool_call_id="id-" + str(i),
            tool_name="question" if i == ix else "shell",
            arguments={"path": "a.py"},
            result="example " * 70 if i == ix else "ok",
            success=False if i == ix else True,
        )
    card.append_text("最后一行。", output_phase="final")
    card.finish_streaming()
    v = card.viewer
    js = v._run_js_sync
    qtbot.waitUntil(lambda: bool(js("document.querySelector('.tool-block')!=null")))
    qtbot.waitUntil(lambda: card.is_layout_height_settled() and v.height() > 40)
    qtbot.wait(350)

    def settled():
        timer = v.__dict__.get("_fold_probe_timer")
        return v._band_pending is None and (timer is None or not timer.isActive()) and not v.__dict__.get("_fold_rows")

    def wait_layout():
        # 初次流式归组可能先展示整组再自动收起。等自然高度、切带和画面都已落定再定位。
        def ready():
            if not settled() or not card.is_layout_height_settled():
                return False
            height = js("!foldFrames.size && document.body.offsetHeight")
            return bool(height and abs(height + 2 - v.height()) <= 1 and settled())

        qtbot.waitUntil(ready, timeout=8000)

    wait_layout()
    bar.setValue(bar.maximum())

    def click(sel):
        rect = js(
            "(()=>{let r=document.querySelector('"
            + sel
            + "').getBoundingClientRect();return [r.x+22,r.y+r.height/2,r.height,r.top]})()"
        )
        pos = QPoint(round(rect[0]), round(rect[1]) + (0 if v.__dict__.get("_plane_active") else v._paint_y))
        print(
            "CLICK",
            mode,
            sel,
            rect,
            v.mapTo(vp, pos).y(),
            bar.value(),
            bar.maximum(),
            v.height(),
            v._paint_y,
            v._image_y,
            flush=True,
        )
        assert vp.rect().contains(v.mapTo(vp, pos)), pos
        qtbot.mouseClick(v, Qt.LeftButton, pos=pos)
        return pos

    tool = f'[data-tool-call-id="id-{ix}"] .tool-block__summary'
    if mode != "original":
        qtbot.waitUntil(
            lambda: bool(js("document.querySelector('.dfx-group-button')?.getAttribute('aria-expanded')==='false'"))
        )
        wait_layout()
        bar.setValue(bar.maximum())
        qtbot.waitUntil(settled)
        click(".dfx-group-button")
        qtbot.waitUntil(
            lambda: bool(
                js(
                    "document.querySelector('.dfx-group-button').getAttribute('aria-expanded')==='true' && !foldFrames.size"
                )
            )
        )
        qtbot.wait(750)
        wait_layout()
        bar.setValue(bar.maximum())
        qtbot.waitUntil(settled)
    if mode == "middle":
        mw._mark_user_scroll_input()
        bar.setValue(bar.value() + v.mapTo(vp, QPoint()).y() - 85)
        qtbot.wait(550)
    print(
        "BAND",
        v._paint_y,
        v._image_y,
        v._surface_height(),
        v.__dict__.get("_plane_active"),
        v.__dict__.get("_shared_canvas"),
        v.devicePixelRatioF(),
        v.height(),
        js("document.body.offsetHeight"),
        flush=True,
    )
    if js("document.querySelector('" + tool + "').getAttribute('aria-expanded')") == "false":
        click(tool)
    qtbot.waitUntil(lambda: bool(js("document.querySelector('details summary')?.offsetHeight && !foldFrames.size")))
    qtbot.wait(800)
    wait_layout()
    js("""window.t=document.querySelector('details summary'); t.style.setProperty('background','#00ffff','important');
    window.tail=document.querySelector('#content-placeholder > :last-child');tail.style.setProperty('background','#ff00ff','important');
    window.record=()=>{let start=performance.now();let samples=window.dom=[];window.stopNow=false;
    requestAnimationFrame(function frame(){if(samples!==window.dom)return;let r=t.getBoundingClientRect();dom.push([Math.round(performance.now()-start),document.body.offsetHeight,t.closest('.dfx-group-body')?.offsetHeight,t.closest('.cm-collapsible').querySelector('.cm-collapsible__body').offsetHeight,document.querySelector('details').offsetHeight,r.top]);if(!stopNow) requestAnimationFrame(frame)})};reportHeight(true);""")
    qtbot.wait(550)
    # 为标题、末行已有节点着色，不插入影响段落外边距的额外元素。
    if mode == "tool":
        js(
            "t.style.removeProperty('background'); window.t=document.querySelector('"
            + tool
            + "'); t.style.setProperty('background','#00ffff','important')"
        )
        qtbot.wait(250)
    rec = []
    comps = []
    busy = False

    # 只截取穿过色标的窄条。抓图触发的递归 paint 不重复采样。
    def sample():
        nonlocal busy
        busy = True
        try:
            img = card.grab(QRect(v.mapTo(card, QPoint()).x() + tx, 0, 4, card.height())).toImage()
            ratio = img.devicePixelRatioF()
            x = 0

            def row(c):
                return next((round(y / ratio) for y in range(img.height()) if img.pixelColor(x, y).name() == c), None)

            top = row("#00ffff")
            end = row("#ff00ff")
            cy = card.mapTo(vp, QPoint()).y()
            comps.append(
                [
                    round((time.monotonic() - start) * 1000),
                    None if top is None else cy + top,
                    bar.value(),
                    bar.maximum(),
                    card.height(),
                    v.height(),
                    None if end is None else card._footer_bar.mapTo(card, QPoint()).y() - end,
                    None if top is None else card.mapToGlobal(QPoint(0, top)).y(),
                ]
            )
        finally:
            busy = False

    timer = QTimer(v)
    timer.setSingleShot(True)
    timer.timeout.connect(sample)

    class Watch(QObject):
        def eventFilter(self, obj, e):
            if e.type() == QEvent.Paint and not busy:
                img = v._image
                d = img.devicePixelRatioF()
                x = round(tx * d)
                y = next((round(y / d) for y in range(img.height()) if img.pixelColor(x, y).name() == "#00ffff"), None)
                base = v.mapTo(vp, QPoint()).y()
                rec.append(
                    [
                        round((time.monotonic() - start) * 1000),
                        None if y is None else base + v._image_y + y,
                        bar.value(),
                        bar.maximum(),
                        card.height(),
                        v.height(),
                        base,
                        v._image_y,
                        y,
                        int(mw._should_follow_bottom()),
                    ]
                )
                if not timer.isActive():
                    timer.start(0)
            return False

    # 模拟宿主在不均匀间隔内丢失部分画面，不阻塞 Qt，也不模拟特定显卡。
    dropped = []
    if mode == "delayed":
        present = v._present_frame

        def jitter(pixels, *args, **kwargs):
            ms = round((time.monotonic() - start) * 1000)
            if (ms < 110 or 145 <= ms < 210) and v.__dict__.get("_fold_pending_heights"):
                dropped.append(ms)
                v._image_generation = -1
                v._send("presented")
                return
            return present(pixels, *args, **kwargs)

        start = time.monotonic()
        monkeypatch.setattr(v, "_present_frame", jitter)

    if mode == "gap":
        # 只延迟第二拍。复现首张中间帧已确认、后续高度尚未回报时探测窗口到期。
        js("""window.raf0 = requestAnimationFrame.bind(window);
        window.requestAnimationFrame = cb => {
            if (cb.name === 'stepFolds' && [...foldFrames.values()].some(m => m.phase > 0) && window.gapArmed) {
                window.gapArmed = false;
                setTimeout(() => raf0(cb), 405);
                return 0;
            }
            return raf0(cb);
        }""")

    watch = Watch()
    places = {"middle": ["middle"], "gap": ["bottom"]}
    for place in places.get(mode, ["bottom", "near"]):
        if place == "bottom":
            bar.setValue(bar.maximum())
        else:
            mw._mark_user_scroll_input()
            bar.setValue(
                bar.maximum() - 70
                if place == "near"
                else bar.value()
                + v.mapTo(vp, QPoint()).y()
                + round(js("t.getBoundingClientRect().top"))
                + v._paint_y
                - 125
            )
        qtbot.wait(450)
        directions = [1, -1] if mode == "gap" else [1, -1, 0]
        if mode == "tool":
            # 距底只剩 70px 而详情更高，允许滚动范围收缩把阅读点钳在新上限。
            directions = [-1] if place == "near" else [-1, 1, 0]
        for direction in directions:
            tx = int(js("t.getBoundingClientRect().left")) + 3
            rec.clear()
            comps.clear()
            start = time.monotonic()
            v.installEventFilter(watch)
            v.update()
            try:
                sample()
                js("window.gapArmed = true;record()" if mode == "gap" else "record()")
                pos = click(tool if mode == "tool" else "details summary")
                if not direction:
                    qtbot.wait(12)
                    qtbot.mouseClick(v, Qt.LeftButton, pos=pos)
                qtbot.wait(850)
                qtbot.waitUntil(settled)
                dom, opened, armed = js(
                    "stopNow=true;[dom,t.getAttribute('aria-expanded')==='true',!!window.gapArmed]"
                    if mode == "tool"
                    else "stopNow=true;[dom,t.parentElement.open,!!window.gapArmed]"
                )
                sample()
                print("RAW", json.dumps([mode, place, direction, dom, rec, comps]), flush=True)
                if mode == "tool":
                    assert opened == (direction >= 0)
                else:
                    assert opened == (direction > 0)
                if mode == "gap":
                    assert not armed
                    assert any(min(comps[0][5], v.height()) < row[5] < max(comps[0][5], v.height()) for row in comps)
                assert rec and comps and dom
                first = comps[0]
                for rows in (rec, comps):
                    for row in rows:
                        _, title, value, maximum, h, vh, *_ = row
                        assert title is not None
                        assert abs(title + value - first[1] - first[2]) <= 2, rows
                        assert abs(h - vh - first[4] + first[5]) <= 2, rows
                        if place == "bottom":
                            assert maximum - value <= 2
                        else:
                            assert abs(value - min(first[2], maximum)) <= 2
                            assert abs(title - first[1] - max(0, first[2] - maximum)) <= 2
                    if direction:
                        assert all((b[1] - a[1]) * direction <= 2 for a, b in zip(rows, rows[1:])), rows
                assert all(r[-1] is not None and abs(r[-1] - r[1] - first[-1] + first[1]) <= 1 for r in comps)
                if place == "bottom":
                    assert all(r[-2] is not None and abs(r[-2] - first[-2]) <= 2 for r in comps), comps
                assert abs(v.height() - dom[-1][1] - 2) <= 1
                if direction:
                    assert (v.height() - first[5]) * direction > 30
                    assert all((b[1] - a[1]) * direction >= -1 for a, b in zip(dom, dom[1:]))
                else:
                    assert abs(first[5] - v.height()) <= 1
            finally:
                timer.stop()
                v.removeEventFilter(watch)
    if mode == "gap":
        js("window.requestAnimationFrame = window.raf0")
    if mode == "delayed":
        print("DROPPED", dropped, flush=True)
        assert dropped
