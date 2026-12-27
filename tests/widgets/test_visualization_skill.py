"""直接使用内置可视化技能中的完整围栏，验证窄消息列与交互反馈。"""

import json
import re
from pathlib import Path
from xml.etree import ElementTree

import pytest

from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer
from plugins.qt_frontend.widgets.servo_view import servo_host_path

SKILL = Path(__file__).resolve().parents[2] / "plugins/system-skills/skills/visualization"


def _example(name, language):
    source = (SKILL / "references" / f"{name}.md").read_text(encoding="utf-8")
    match = re.search(rf"^```{language}\n(.*?)\n```$", source, re.MULTILINE | re.DOTALL)
    assert match, name
    return match[1]


def test_flow_atlas_has_static_diagram_and_motion():
    root = ElementTree.fromstring(_example("flow-atlas", "svg"))
    ns = {"s": "http://www.w3.org/2000/svg"}
    for tag in ("title", "desc", "text", "path", "animate"):
        assert root.find(f".//s:{tag}", ns) is not None, tag


@pytest.mark.skipif(servo_host_path() is None, reason="需要构建 drifox-servo-host")
@pytest.mark.parametrize(
    "name, label, action, expected",
    [
        ("mechanism", "#travel", "move('180')", "行程 0.0 / 92"),
        ("benchmark-story", "#delta", "document.querySelectorAll('button')[2].click()", "+25%"),
        ("optics-lab", "#outangle", "document.querySelectorAll('button')[1].click()", "全反射"),
        ("terrain", "#level", "move('0.8')", "0.80"),
    ],
)
def test_widget_in_narrow_message(qtbot, name, label, action, expected):
    view = CodeWebViewer()
    qtbot.addWidget(view)
    view.resize(380, 810)
    view.show()
    qtbot.waitUntil(lambda: view._is_js_ready, timeout=16000)
    js = view._run_js_sync
    js("addEventListener('message', e => { if (e.data?.testResult) window.testResult = e.data.testResult })")
    # 仅向测试用副本追加探针，在沙箱中读数，不放宽跨域限制。
    probe = """
<script>
addEventListener('load', () => requestAnimationFrame(() => {
    const move = value => {
        const input = document.querySelector('input');
        input.value = value;
        input.dispatchEvent(new Event('input'));
    };
    const read = () => document.querySelector('LABEL').textContent;
    const fits = () => innerWidth > 0 && document.body.scrollWidth <= innerWidth + 1;
    const before = [read(), fits()];
    ACTION;
    parent.postMessage({testResult: JSON.stringify([before, [read(), fits()]])}, '*');
}));
</script>""".replace("LABEL", label).replace("ACTION", action)
    view.append_chunk("```widget\n" + _example(name, "widget") + probe + "\n```")
    view.finish_streaming()
    qtbot.waitUntil(lambda: bool(js("window.testResult")), timeout=9000)
    (start, fits_before), (result, fits_after) = json.loads(js("window.testResult"))
    assert start != result == expected
    assert fits_before and fits_after
