"""真实工具结果的二级 details，含父级反向、Qt 布局和画布像素。"""

import json
import time

import pytest
from PyQt5.QtCore import QEvent, QObject, QPoint, QTimer


def _matches_dom_height(view, js, minimum=0):
    """Retry a missing JS response, but never accept an absent or invalid height."""
    value = js("document.body.offsetHeight")
    return type(value) in (int, float) and view.height() == value + 2 and view.height() > minimum


@pytest.mark.ui
@pytest.mark.parametrize("late", [False, True], ids=["normal", "late"])
def test_nested_tool_frames(ui_app, qtbot, monkeypatch, late):
    from plugins.qt_frontend.widgets.render_helpers import render_tool_block
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    mw = ui_app["chat_window"]
    area = mw.chat_scroll_area
    bar = area.verticalScrollBar()
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(mw)
    prev = mw._append_assistant_message()
    qtbot.waitUntil(lambda: bool(prev.viewer and prev.viewer._is_js_ready))
    prev.start_streaming_anim()
    prev.append_text("前文。\n\n" * 50)
    prev.finish_streaming()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    card = mw._append_assistant_message()
    qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready))
    card.start_streaming_anim()
    card.append_text("本轮完成。")
    card.finish_streaming()
    view = card.viewer
    js = view._run_js_sync
    qtbot.waitUntil(
        lambda: card.is_layout_height_settled() and bool(js("document.body.textContent.includes('本轮完成')"))
    )
    tool = render_tool_block("edit", {"path": "test.py"}, result="example " * 70, success=False)
    html = (
        '<div style="background:#00ffff;height:6px"></div>' + tool + '<div style="background:#ff00ff;height:6px"></div>'
    )
    assert js(
        """
        document.getElementById('content-placeholder').innerHTML = """
        + json.dumps(html)
        + """;
        document.documentElement.removeAttribute('data-reduce-motion');
        window._dfxMotion = {matches:false};
        window.outerButton = document.querySelector('.tool-block__summary');
        window.outerPanel = outerButton.nextElementSibling;
        window.innerDetail = outerPanel.querySelector('details');
        window.innerButton = innerDetail.querySelector('summary');
        window.recordFold = function(button, reverse) {
            window.trace = [];
            window.turn = [];
            const start = performance.now();
            function sample() {
                trace.push([Math.round(performance.now()-start),document.body.offsetHeight,
                    outerPanel.offsetHeight,innerDetail.offsetHeight,innerButton.getBoundingClientRect().top]);
            }
            sample();
            button.click();
            requestAnimationFrame(function frame() {
                sample();
                if (reverse === 2 && !turn.length && foldFrames.has(innerDetail) && innerDetail.offsetHeight < trace[0][3]) {
                    outerButton.click();
                    turn.push(outerPanel.offsetHeight);
                } else if (reverse === 2 && turn.length === 1 && outerPanel.offsetHeight < turn[0]) {
                    turn.push(outerPanel.offsetHeight);
                    outerButton.click();
                    turn.push(outerPanel.offsetHeight);
                    sample();
                } else if (reverse === true && !turn.length && foldFrames.has(innerDetail) && innerDetail.offsetHeight > trace[0][3]) {
                    outerButton.click();
                    const closeFrom = outerPanel.offsetHeight;
                    outerButton.click();
                    turn.push(closeFrom, outerPanel.offsetHeight, foldFrames.get(outerPanel)?.to);
                    sample();
                }
                if (foldFrames.size || groupReportFrame) requestAnimationFrame(frame);
            });
        };
        reportHeight(true);
        !!innerButton && outerButton.getAttribute('aria-expanded') === 'true'
    """
    )
    qtbot.waitUntil(lambda: _matches_dom_height(view, js, 60))
    bar.setValue(bar.maximum())
    qtbot.wait(300)
    paints = []

    def pixels():
        image = view._image
        ratio = image.devicePixelRatioF()
        x = round(20 * ratio)
        origin = view.mapTo(card, QPoint()).y() + view._image_y
        footer = card._footer_bar.mapTo(card, QPoint()).y()
        top = next((y for y in range(image.height()) if image.pixelColor(x, y).name() == "#00ffff"), None)
        end = next((y for y in reversed(range(image.height())) if image.pixelColor(x, y).name() == "#ff00ff"), None)
        return [
            None if top is None else origin + round(top / ratio),
            None if end is None else footer - origin - round(end / ratio),
        ]

    qtbot.waitUntil(lambda: None not in pixels())
    margins = pixels()
    overhead = card.height() - view.height()

    composites = []
    grabbing = False

    def capture():
        nonlocal grabbing
        grabbing = True
        try:
            image = card.grab().toImage()
            dpr = image.devicePixelRatioF()
            x = round((view.mapTo(card, QPoint()).x() + 20) * dpr)
            footer = card._footer_bar.mapTo(card, QPoint()).y()
            top = image.pixelColor(x, round((margins[0] + 2) * dpr)).name()
            bottom = image.pixelColor(x, round((footer - margins[1] - 2) * dpr)).name()
            composites.append([card.height(), top, bottom])
        finally:
            grabbing = False

    timer = QTimer(view)
    timer.setSingleShot(True)
    timer.timeout.connect(capture)

    class Watch(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Paint and not grabbing:
                if not timer.isActive():
                    timer.start(0)
                paints.append(
                    [
                        round((time.monotonic() - start) * 1000),
                        card.height(),
                        view.height(),
                        bar.maximum() - bar.value(),
                        *pixels(),
                    ]
                )
            return False

    # 模拟合成器丢失最后几个带标记的帧，保留真实 DOM 时钟、QTimer 和后续重绘。
    # 首次内层开合遮断 550ms，超过 400ms 探测窗。期间不能用未绘出的高度改布局。
    dropped = []
    present = view._present_frame
    original = view.height()

    def delayed(pixels, *args, **kwargs):
        if not expanded and time.monotonic() - start < 0.55 and view.__dict__.get("_fold_pending_heights"):
            if not dropped:
                view.update()  # 延迟窗口内强制一次真实重绘，检查旧画面仍贴合。
            dropped.append([round((time.monotonic() - start) * 1000), view.height(), card.height()])
            view._image_generation = -1
            view._send("presented")
            return
        return present(pixels, *args, **kwargs)

    if late:
        monkeypatch.setattr(view, "_present_frame", delayed)

    watch = Watch()
    start = time.monotonic()
    view.installEventFilter(watch)
    try:
        expanded = None
        for action, direction in [
            ("innerButton", 1),
            ("innerButton", -1),
            ("innerButton,true", 1),
            ("outerButton", -1),
            ("outerButton", 1),
            ("innerButton,2", 0),
        ]:
            paints.clear()
            composites.clear()
            start = time.monotonic()
            js("recordFold(" + action + ")")
            qtbot.waitUntil(lambda: bool(js("trace.length > 1 && !foldFrames.size && !groupReportFrame")))
            qtbot.waitUntil(lambda: _matches_dom_height(view, js))
            qtbot.wait(120)
            dom = js("trace")
            turn = js("turn")
            print("NEST", action, direction, "DOM", dom, "QT", paints, "TURN", turn, flush=True)
            print("COMPOSITE", action, direction, composites, flush=True)
            assert composites and all(top == "#00ffff" and bottom == "#ff00ff" for _, top, bottom in composites)
            if late and expanded is None:
                print("DELAY", dropped, flush=True)
                assert dropped and all(h == original for _, h, _ in dropped)
                assert all(h == original for ms, _, h, *_ in paints if ms < 550)
            assert paints
            if direction == 0:
                assert len(turn) == 3 and turn[0] > turn[1] and abs(turn[1] - turn[2]) <= 1
                assert not js("innerDetail.open") and js("outerButton.getAttribute('aria-expanded')") == "true"
            for rows, idx in [(dom, 1), (paints, 1), (paints, 2)]:
                deltas = [b[idx] - a[idx] for a, b in zip(rows, rows[1:]) if abs(b[idx] - a[idx]) > 1]
                if direction:
                    assert deltas and all(delta * direction > 0 for delta in deltas), rows
                else:
                    assert deltas and not any(a > 0 > b for a, b in zip(deltas, deltas[1:])), rows
            assert all(
                abs(c - v - overhead) <= 2
                and bottom <= 2
                and top is not None
                and gap is not None
                and abs(top - margins[0]) <= 2
                and abs(gap - margins[1]) <= 2
                for _, c, v, bottom, top, gap in paints
            ), (margins, paints)
            if direction and action.startswith("innerButton"):
                assert any(
                    dom[0][3] < r[3] < dom[-1][3] if direction > 0 else dom[0][3] > r[3] > dom[-1][3] for r in dom
                )
                assert max(r[4] for r in dom) - min(r[4] for r in dom) <= 1
            if action == "innerButton":
                assert len({row[2] for row in paints}) >= 2, paints
            if direction > 0:
                if expanded is None:
                    expanded = dom[-1][2]
                assert js("innerDetail.open") and dom[-1][2] == expanded
            if "true" in action:
                assert len(turn) == 3 and abs(turn[0] - turn[1]) <= 1 and abs(turn[2] - expanded) <= 1
    finally:
        timer.stop()
        view.removeEventFilter(watch)


@pytest.mark.ui
def test_live_nested_result_during_append(ui_app, qtbot):
    """普通工具的预览仅有 300 字符，使用完整保留回答的 question 走真实嵌套入口。"""
    from tests.ui.test_history_first_paint import _reset_to_empty_session

    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(mw)
    card = mw._append_assistant_message()
    qtbot.waitUntil(lambda: bool(card.viewer and card.viewer._is_js_ready))
    view = card.viewer
    js = view._run_js_sync
    card.start_streaming_anim()
    card.append_tool_result(
        tool_call_id="nested-question",
        tool_name="question",
        arguments={"path": "a.py"},
        result="test output number 1. " * 26,
        success=False,
    )
    card.append_text("正在执行。")
    qtbot.waitUntil(lambda: bool(js("document.querySelector('.tool-block details summary')?.offsetHeight")))
    qtbot.waitUntil(lambda: _matches_dom_height(view, js))
    qtbot.wait(200)
    paints = []

    class Watch(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Paint:
                paints.append([card.height(), view.height()])
            return False

    watch = Watch()
    view.installEventFilter(watch)
    try:
        assert js("""
            window.liveTrace = [];
            window.endLive = false;
            requestAnimationFrame(function sample(){
                liveTrace.push([document.body.offsetHeight, document.querySelector('.tool-block details').offsetHeight]);
                if (!endLive) requestAnimationFrame(sample);
            });
            document.querySelector('.tool-block details summary').click();
            !!window._streamingActive
        """)
        qtbot.wait(60)
        card.append_text("追加正文。\n\n" * 4)
        qtbot.waitUntil(lambda: bool(js("!foldFrames.size && document.body.textContent.includes('追加正文')")))
        qtbot.waitUntil(lambda: _matches_dom_height(view, js))
        qtbot.wait(180)
        dom = js("window.endLive=true;liveTrace")
        print("STREAM", dom, paints, flush=True)
        assert dom[-1][1] > dom[0][1] and paints
        for rows in (dom, paints):
            for idx in (0, 1):
                assert all(b[idx] >= a[idx] - 1 for a, b in zip(rows, rows[1:])), rows
    finally:
        view.removeEventFilter(watch)
        js("window.endLive = true")
        card.finish_streaming()
    qtbot.waitUntil(lambda: bool(js("!window._streamingActive && document.querySelector('.tool-block details')?.open")))
    qtbot.waitUntil(lambda: _matches_dom_height(view, js))
