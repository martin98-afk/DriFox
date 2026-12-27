"""用本机字体列表与本地 Servo 测量外观页下拉的建立、展开和配置回填。"""

from statistics import median

import pytest
from PyQt5.QtGui import QFontDatabase

from tests.widgets.test_settings_visual_layout import settings_dom  # noqa: F401

pytestmark = pytest.mark.perf


def test_font_options(settings_dom):  # noqa: F811
    import json

    _, js = settings_dom
    families = QFontDatabase().families()
    if len(families) < 10:
        pytest.skip("当前环境的系统字体不足十项")
    options = [{"label": family, "value": family} for family in families]
    js("window.fontOptions=" + json.dumps(options))
    results = js("""(() => {
        const times = [];
        const root = document.getElementById('root');
        for (let i=0; i<7; i++) {
            const start = performance.now();
            const row = {key:'font-test', font:true, local:true, options:fontOptions};
            const wrap = makeSelect(row, fontOptions[0].value, '');
            root.prepend(wrap);
            void wrap.offsetHeight;
            const built = performance.now(), btn = wrap.querySelector('.select');
            btn.click();
            void wrap.offsetHeight;
            const opened = performance.now();
            const count = wrap.querySelectorAll('li').length;
            btn.click();
            const closed = performance.now();
            for (let k=1; k<=8; k++) window.__setValue(row.key, fontOptions[k].value);
            times.push([built-start, opened-built, performance.now()-closed,count,
                        btn.textContent===fontOptions[8].label]);
            wrap.remove();
        }
        return times;
    })()""")
    assert results and all(r[4] for r in results)
    print(f"{len(families)} 种字体，首次建控件 / 展开 / 回填八次 / 挂载行数 {results[0][:4]}")
    print("预热后中位", [round(median(series), 3) for series in list(zip(*results[1:]))[:4]])


def test_palette_switch_with_long_names(qtbot):
    from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage
    from plugins.qt_frontend.widgets.servo_view import servo_host_path
    from tests.perf.test_chat_settings_render_cost import _evaluate

    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    models = [{"name": f"model-{i}-" + "long-name-" * 8, "enabled": True} for i in range(80)]
    row = {"type": "models", "key": "models", "items": models}
    page = SettingsWebPage({"sections": [{"rows": [row]}]}, values_provider=dict, writers={})
    qtbot.addWidget(page)
    page.resize(675, 460)
    page.show()
    qtbot.waitUntil(lambda: bool(page._view and page._committed_height), timeout=10000)
    try:
        samples = _evaluate(
            page._view,
            """(() => {
            const css = document.getElementById('theme').textContent;
            if (document.querySelectorAll('.model-name').length !== 80) return [];
            return Array.from({length:7},(_,i)=>{
                const start = performance.now();
                window.__applyTheme(css + '#root .model-name{color:'+(i%2?'#123456':'#456789')+'}', 'light');
                void document.body.offsetHeight;
                return performance.now()-start;
            });
        })()""",
        )
        assert len(samples) == 7
        print(f"80 行更换配色中位 {median(samples[1:]):.2f} ms")
        widths = _evaluate(
            page._view,
            """(() => {
            const root = document.getElementById('root');
            const times = Array.from({length:7},(_,i)=>{
                const start = performance.now();
                root.style.width = (i%2 ? 629 : 630)+'px';
                fitAll(root);
                void document.body.offsetHeight;
                return performance.now()-start;
            });
            const names = [...root.querySelectorAll('.model-name')];
            if (names.some(n=>n.scrollWidth>n.clientWidth+1)) return [];
            return times;
        })()""",
        )
        assert len(widths) == 7
        print(f"80 行宽度微调中位 {median(widths[1:]):.2f} ms")
    finally:
        page.hide()
        page._view.shutdownRenderer()
