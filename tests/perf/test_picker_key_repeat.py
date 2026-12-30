"""真实 Servo 选模列表，计时包含键盘事件派发和最后一次排版。"""

from statistics import median

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.widgets.test_picker_window import page  # noqa: F401

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要 Servo 宿主")]


@pytest.mark.parametrize(("key", "steps"), [("Arrow", 4), ("Page", 2)])
def test_picker_key_burst(page, key, steps):  # noqa: F811
    _, js = page
    assert (
        js("""(() => {
        input.value = 'model-';
        input.oninput();
        window.burst = (key, steps) => {
            const move = direction => input.dispatchEvent(new KeyboardEvent('keydown', {
                key:key + direction, bubbles:true
            }));
            const start = performance.now();
            for (let i=0; i<steps; i++) move('Down');
            const far = active.model.id;
            for (let i=0; i<steps; i++) move('Up');
            void list.offsetHeight;
            return [performance.now() - start, far, active.model.id, list.querySelectorAll('.pointed').length];
        };
        return visible.length;
    })()""")
        == 600
    )
    samples = []
    for _ in range(14):
        elapsed, far, current, marked = js(f"burst('{key}', {steps})")
        assert far >= steps and current == 0 and marked == 1
        samples.append(elapsed)
    print(f"600 个模型，{steps * 2} 次 {key} 连键，中位 {median(samples[2:]):.3f} ms，最大 {max(samples[2:]):.3f} ms")
