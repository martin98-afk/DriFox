"""选模浮层。数据准备与 Servo 内部操作分开采样，包含布局读取。"""

from statistics import median
from time import perf_counter

import pytest

from plugins.qt_frontend.widgets.cards.settings.model_selector_card import ModelSelectorCardContent
from plugins.qt_frontend.widgets.servo_view import servo_host_path

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")]


@pytest.fixture
def picker_page(qtbot):
    picker = ModelSelectorCardContent()
    qtbot.addWidget(picker)
    picker.resize(562, 450)

    def js(script):
        results = []
        picker._view.runJavaScript(script, results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=15000)
        return results[0]

    yield picker, js
    picker.hide()
    picker._release()


def test_large_picker(picker_page, qtbot):
    picker, js = picker_page
    rows = [(f"本地 {i}", [f"demo-model-{n:03}" for n in range(160)], i == 2) for i in range(4)]
    times = []
    for _ in range(6):
        started = perf_counter()
        picker.set_providers_data(rows, "本地 2", "demo-model-133")
        times.append(1000 * (perf_counter() - started))
    print(f"选模数据准备 640 行 首次 {times[0]:.2f} ms  重复中位 {median(times[1:]):.2f} ms")
    picker.show()
    qtbot.waitUntil(lambda: picker._ready and picker._web_height > 0, timeout=15000)

    assert js("visible.length") == 640
    script = """(() => {
        const timings = [];
        for (const q of ['1','13','133','','本地 2','xyz','']) {
            const start = performance.now();
            input.value = q;
            input.oninput();
            list.getBoundingClientRect();
            timings.push(performance.now() - start);
        }
        return timings;
    })()"""
    samples = [js(script) for _ in range(5)]
    timings = [round(median(series), 2) for series in zip(*samples)]
    mounted = js("list.querySelectorAll('.model').length")
    print("Servo 筛选 ms", timings, "已挂载行数", mounted)
    assert 0 < mounted < 80
    assert js("visible.length") == 640


@pytest.mark.parametrize("providers", [4, 80])
def test_picker_scroll_geometry(picker_page, qtbot, providers):
    picker, js = picker_page
    models = [f"demo-model-{i:03}" for i in range(640 // providers)]
    picker.set_providers_data([(f"本地 {i}", models, False) for i in range(providers)], "本地 2", models[3])
    picker.show()
    qtbot.waitUntil(lambda: picker._ready and picker._web_height > 0, timeout=15000)
    assert js("[groups.length, visible.length]") == [providers, 640]

    # 先预热，计时和 DOM 读取计数分开做，末次强制排版包含最后一批挂载行。
    js("""window.scrollBatch = (step=47) => {
        const started = performance.now();
        for (let i=1; i<=32; i++) {
            list.scrollTop = step * i;
            list.onscroll();
        }
        list.getBoundingClientRect();
        return performance.now() - started;
    }; window.rewindList = () => {
        list.scrollTop = 0;
        list.onscroll();
        list.getBoundingClientRect();
    }; rewindList(); scrollBatch()""")
    # 小步在缓冲区内滚动，大步会换行并触发布局。
    small = median(js("rewindList(); scrollBatch(1)") for _ in range(7))
    elapsed = median(js("rewindList(); scrollBatch()") for _ in range(7))
    reads = js("""(() => {
        rewindList();
        const original = Element.prototype.getBoundingClientRect;
        const bodies = new Set(groups.map(g => g.body));
        let reads = 0;
        Element.prototype.getBoundingClientRect = function() {
            if (bodies.has(this)) reads++;
            return original.call(this);
        };
        try { scrollBatch(); } finally { Element.prototype.getBoundingClientRect = original; }
        return reads;
    })()""")
    print(
        f"Servo {providers} 组 640 行 连滚 32 步 中位 1px {small:.2f} ms 47px {elapsed:.2f} ms 分组测量 {reads:.0f} 次"
    )
    assert js("list.scrollTop") == 47 * 32
    assert reads == 0

    # 用真实分组边界作参照，跨屏跳转、折叠和字号变化后可见范围不能只剩空占位。
    js("""window.covered = fraction => {
        list.scrollTop = (list.scrollHeight - list.clientHeight) * fraction;
        list.onscroll();
        const area = list.getBoundingClientRect();
        let checked = 0;
        for (const g of groups) {
            if (g.section.hidden || g.body.hidden) continue;
            const box = g.body.getBoundingClientRect();
            const step = box.height / g.matches.length;
            for (const item of g.matches) {
                const y = box.top + (item.index + .5) * step;
                if (y < area.top || y >= area.bottom) continue;
                if (!item.node?.isConnected || Math.abs(item.node.getBoundingClientRect().top + step/2 - y) > 1)
                    return false;
                checked++;
            }
        }
        return checked > 0 && list.querySelectorAll('.model').length < 48;
    };
    """)
    assert js("covered(.65) && covered(1) && covered(0)")
    assert js("fold(groups[0]); covered(.35)")
    picker.resize(375, 450)
    qtbot.waitUntil(lambda: js("document.body.classList.contains('compact')"))
    assert js("covered(.55)")
    assert js("""document.body.style.fontSize = getComputedStyle(document.body).fontSize === '18px' ? '13px' : '18px';
        layout(); covered(.85)""")
    assert js("input.value = '03'; input.oninput(); covered(.5)")
    assert js("""(() => {
        input.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowUp', bubbles:true}));
        return active === visible[visible.length - 1] && active.node?.isConnected
            && active.node.getBoundingClientRect().bottom <= list.getBoundingClientRect().bottom + 1
            && input.getAttribute('aria-activedescendant') === active.node.id;
    })()""")
