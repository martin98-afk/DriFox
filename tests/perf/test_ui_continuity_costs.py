"""连续操作的同步耗时，含真实 SVG 图标和 Servo 布局。"""

from pathlib import Path
from statistics import median
from time import perf_counter
from types import SimpleNamespace

import pytest
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend import dependencies
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.widgets.test_picker_window import page  # noqa: F401
from tests.widgets.test_workbench_tab_drag import _make_panel

pytestmark = pytest.mark.perf


def test_plugin_tabs_refresh(qtbot, monkeypatch, qapp):
    host, panel, _ = _make_panel()
    qtbot.addWidget(host)
    path = Path(__file__).resolve().parents[2] / "plugins/file-tree/icon.svg"
    plugin = SimpleNamespace(icon_config={"light": str(path)})
    manager = SimpleNamespace(get_plugin=lambda name: plugin)
    monkeypatch.setattr(dependencies, "extensions_manager", lambda: manager)
    for i in range(60):
        panel.open_card_tab(str(i), f"文档 {i}", QWidget(), activate=False, plugin_name="file-tree")
    host.show()
    times = []
    for _ in range(23):
        qapp.processEvents()
        start = perf_counter()
        panel._rebuild_tab_bar()
        times.append(1000 * (perf_counter() - start))
    assert not panel._tab_buttons[-1]._icon_label.pixmap().isNull()
    print(f"60 个插件页签重复同步 中位 {median(times[3:]):.3f} ms  最大 {max(times[3:]):.3f} ms")


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_picker_progressive_search(page):  # noqa: F811
    _, js = page
    samples = []
    for _ in range(6):
        for query, count in (("model-", 600), ("model-1", 300), ("model-19", 30), ("model-1", 300), ("", 600)):
            duration, found = js(f"""(() => {{
                const start = performance.now();
                input.value = {query!r};
                input.oninput();
                void list.offsetHeight;
                return [performance.now() - start, visible.length];
            }})()""")
            assert found == count
            samples.append(duration)
    print(f"600 个模型连续筛选 中位 {median(samples[5:]):.3f} ms  最大 {max(samples[5:]):.3f} ms")


def test_live_user_bubble_resize(qapp, qtbot):
    from plugins.qt_frontend.widgets.card_viewers import PlainTextViewer

    host = QWidget()
    qtbot.addWidget(host)
    host.resize(920, 680)
    bubbles = []
    for i in range(12):
        viewer = PlainTextViewer(host, initial_cap=780)
        viewer.move(10, i * 54)
        viewer.set_text(f"第 {i} 轮 · 查看构建输出 🐾  {i * 13}")
        bubbles.append(viewer)
    host.show()
    qapp.processEvents()
    for item in bubbles:
        item.update_height()  # 等待显示后的真实字体生效，再测连续调宽。
    sizes = [item.size() for item in bubbles]
    samples = []
    for width in range(770, 449, -8):
        start = perf_counter()
        for item in bubbles:
            item.set_width_cap(width)
        samples.append(1000 * (perf_counter() - start))
        assert [item.size() for item in bubbles] == sizes
    print(f"12 条短消息连续调宽 中位 {median(samples):.3f} ms  最大 {max(samples):.3f} ms")
