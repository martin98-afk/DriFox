"""反复读取布局时校验同步修改、滚动、命中和最终像素。"""

import pytest

from plugins.qt_frontend.widgets.servo_view import ServoView, servo_host_path


@pytest.mark.perf
@pytest.mark.skipif(servo_host_path() is None, reason="需要真实 Servo 宿主")
def test_repeated_layout_queries(qtbot):
    view = ServoView()
    qtbot.addWidget(view)
    view.resize(400, 280)
    view.show()
    with qtbot.waitSignal(view.loadFinished, timeout=15000):
        view.setHtml(
            '<!doctype html><body style="margin:0;background:white">'
            '<div id="box" style="background:#0066cc;height:60px;width:80px"></div>'
            '<div style="height:900px"></div></body>'
        )
    result = []
    view.runJavaScript(
        """(() => {
            const box = document.getElementById("box");
            const start = performance.now();
            for (let i = 0; i < 80; i++) {
                const wide = i % 2 === 1;
                const width = wide ? 240 : 80;
                box.style.width = width + "px";
                for (let j = 0; j < 200; j++) {
                    if (box.offsetWidth !== width || box.getBoundingClientRect().width !== width ||
                        box.clientWidth !== width) return "stale geometry";
                }
                if ((document.elementFromPoint(160, 20) === box) !== wide) return "stale hit";
            }
            const elapsed = performance.now() - start;
            window.scrollTo(0, 40);
            if (box.getBoundingClientRect().top !== -40) return "stale scroll";
            window.scrollTo(0, 0);
            return elapsed;
        })()""",
        result.append,
    )
    qtbot.waitUntil(lambda: bool(result), timeout=20000)
    assert isinstance(result[0], (float, int)), result
    print("LAYOUT_QUERY_MS", result[0])
    qtbot.waitUntil(lambda: view.grab().toImage().pixelColor(160, 20).name() == "#0066cc", timeout=5000)
