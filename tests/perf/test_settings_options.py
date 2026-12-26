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
