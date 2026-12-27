"""跨回复查找、跳页、模型元数据落盘。计时用于同机对照。"""

from statistics import median
from time import perf_counter

import pytest

from plugins.qt_frontend.widgets.message_search import search_highlight_script
from plugins.qt_frontend.widgets.servo_view import servo_host_path
from tests.widgets.test_message_search import search_page  # noqa: F401
from tests.widgets.test_picker_window import page  # noqa: F401

pytestmark = pytest.mark.perf


def test_find_jump_between_replies(search_page):  # noqa: F811
    load, js = search_page
    load("<p>" + "条目 <b>结果</b> " * 1200 + "</p>")
    first = []
    for _ in range(6):
        js(search_highlight_script("", -1) + ";void document.body.offsetHeight")
        first.append(
            js(
                "(()=>{const t=performance.now();const top="
                + search_highlight_script("结果", 0)
                + ";if (top===null) throw Error('未定位');return performance.now()-t})()"
            )
        )
    print(f"首次标记并定位 1200 处匹配 中位 {median(first):.2f} ms  最大 {max(first):.2f} ms")
    js(search_highlight_script("结果", -1))
    for index in (0, -1):
        script = search_highlight_script("结果", index)
        samples = []
        for _ in range(10):
            js(search_highlight_script("结果", -1 if index == 0 else 0))
            samples.append(
                js(
                    "(()=>{const t=performance.now();" + script + ";void document.body.offsetHeight;"
                    "return performance.now()-t})()"
                )
            )
        print(f"回复高亮 {index} 中位 {median(samples):.2f} ms  最大 {max(samples):.2f} ms")


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_picker_arrow_and_scroll(page):  # noqa: F811
    _, js = page
    for name, code in (
        ("方向键", "input.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',bubbles:true}))"),
        ("滚动", "list.scrollTop+=120;list.onscroll()"),
    ):
        js("input.value='model-';input.oninput()")
        samples = [
            js("(()=>{const t=performance.now();" + code + ";void list.offsetHeight;return performance.now()-t})()")
            for _ in range(24)
        ]
        print(f"选模{name} 中位 {median(samples):.2f} ms  最大 {max(samples):.2f} ms")


def test_model_cache_io(tmp_path):
    from plugins.conversation_engine.core.modelmeta import models_dev_sync as sync

    models = {
        f"模型-{i}": {
            "input": 0.00113,
            "cost": {"input": 1.0, "output": 2.0, "cache_read": 0.3},
            "name": f"模型-{i}",
            "supports_vision": True,
            "note": "文本内容" * 40,
            "context": 123456,
        }
        for i in range(4000)
    }
    data = dict(
        model_capabilities=models, model_capabilities_partitioned={"p": models}, provider_models={"p": list(models)}
    )
    path = tmp_path / "cache.json"
    samples = []
    for _ in range(12):
        start = perf_counter()
        sync._save_cache(data, path)
        samples.append((perf_counter() - start) * 1000)
    assert sync._load_cache(path) == data
    print(f"4000 个模型缓存落盘 {median(samples[2:]):.2f} ms  文件 {path.stat().st_size} B")


@pytest.mark.parametrize("tree", [True, False])
def test_open_tab_hover(qapp, qtbot, monkeypatch, tree):
    from PyQt5.QtCore import QEvent, QPoint

    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets.tab_panel import TabItem

    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    item = TabItem("构建长文档的历史会话 " * 12, project_initials="DF", project_color="#3485af")
    qtbot.addWidget(item)
    item.set_tree_row(tree)
    item.set_tree_subtitle("对比这次更新中 18 条会话切换的表现" * 5, "12 分钟前")
    item.resize(248, item.height())
    item.show()
    qapp.processEvents()
    samples = []
    before = item._title_label.width()
    label = item._sub_time if tree else item._title_label
    pos = label.mapTo(item, QPoint())
    for i in range(44):
        start = perf_counter()
        item.enterEvent(QEvent(QEvent.Enter))
        qapp.processEvents()
        delta = (before - item._title_label.width(), pos.x() - label.mapTo(item, QPoint()).x())
        item.leaveEvent(QEvent(QEvent.Leave))
        qapp.processEvents()
        if i >= 4:
            samples.append((perf_counter() - start) * 1000)
    print(
        f"原生 Qt TabItem 树行={tree} 标题宽与时间位移 {delta} px "
        f"P50 {median(samples):.3f} ms P95 {sorted(samples)[37]:.3f} ms"
    )


def test_pin_plugin(qapp, qtbot, monkeypatch):
    from unittest.mock import patch

    from PyQt5.QtCore import QCoreApplication, QEvent

    from plugins.qt_frontend.widgets import tab_panel

    with patch("plugins.integrations.sync.config_sync.ConfigSyncService.resume_if_bound"):
        panel = tab_panel.TabPanel()
    qtbot.addWidget(panel)
    panel.set_mode("list", persist=False)
    panel.resize(250, 880)
    entries = [
        dict(kind="card", key=str(i), title=f"示例 {i}", plugin_name=f"p{i}", priority=0, badge=None) for i in range(20)
    ]
    snapshot = dict(pinned=[], entries=entries, system=entries, custom=[])
    monkeypatch.setattr(tab_panel, "_collect_sidebar_entries", lambda pm: snapshot)
    panel.refresh_ui_plugins()
    panel.show()
    qapp.processEvents()
    samples = []
    for i in range(16):
        previous = set(panel._system_plugin_buttons)
        snapshot["pinned"] = ["p19"] if i % 2 == 0 else []
        snapshot["system"] = [entries[-1], *entries[:-1]] if snapshot["pinned"] else entries
        start = perf_counter()
        panel.refresh_ui_plugins()
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        if i >= 2:
            samples.append(1000 * (perf_counter() - start))
        assert panel._system_plugin_buttons[0]._card_id == ("19" if i % 2 == 0 else "0")
    count = len(previous.intersection(panel._system_plugin_buttons))
    print(f"固定或取消固定 20 个常驻入口，复用 {count} 行 中位 {median(samples):.2f} ms 最大 {max(samples):.2f} ms")
