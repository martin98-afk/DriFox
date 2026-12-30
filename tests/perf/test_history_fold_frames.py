"""历史项目展开的主线程收尾与逐帧裁切开销。"""

from statistics import median

import pytest

from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.plugins.test_history_fold_focus import _tree

pytestmark = [pytest.mark.perf, pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")]


def test_history_fold_frames(qtbot, monkeypatch):
    js = _tree(qtbot, monkeypatch, True, size=5000, projects=14)
    # 14 个项目共 84 行。单独计量一次展开过程的脚本，不含等待下一帧或桌面合成。
    assert js("""(() => {
        folds.set('section:projects', {from:0, to:1, value:0, start:performance.now(), duration:150});
        syncFoldRows();
        return movingRows.length === 84;
    })()""")
    times = []
    for _ in range(12):
        elapsed, writes = js("""(() => {
            const style = CSSStyleDeclaration.prototype;
            const set = style.setProperty;
            let writes = 0;
            style.setProperty = function(...args) {
                if (args[0] === '--fold-height') writes++;
                return set.apply(this, args);
            };
            try {
                const start = performance.now();
                for (let i = 0; i < 10; i++) {
                    folds.get('section:projects').value = 1 - (1 - i/9)**2;
                    paintFoldRows();
                }
                return [performance.now() - start, writes];
            } finally {
                style.setProperty = set;
            }
        })()""")
        assert 84 <= writes <= 2 * 84 + 10
        times.append(elapsed)
    print(f"84 行 10 帧裁切，脚本中位 {median(times):.3f} ms，末次写入 {writes} 次")
    assert js("folds.clear(); prefs.layout = 'merged'; draw(); list.items.length >= 5000 && list.isVirtual()")
    times.clear()
    for _ in range(12):
        elapsed, reused = js("""(() => {
            const items = list.items;
            const now = performance.now();
            folds.set('section:projects', {from:0, to:1, value:0, start:now, duration:150});
            stepFolds(now + 300);
            host.scrollHeight;
            return [performance.now() - now, list.items === items];
        })()""")
        assert reused
        times.append(elapsed)
    print(f"5000 条合并历史展开收尾，含强制排版中位 {median(times):.3f} ms")
