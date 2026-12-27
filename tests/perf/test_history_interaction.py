"""测量长会话滚动、离屏回收及模型列表交互，使用 Qt 和 Servo 离屏执行。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QScrollArea, QWidget

from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout
from tests.widgets.test_provider_model_interactions import model_list as model_list_js  # noqa: F401
from tests.widgets.test_virtual_scroll_recycle_rebuild_loop import win as history_window  # noqa: F401

pytestmark = pytest.mark.perf


def test_scroll_through_1800_placeholders(qapp, qtbot):
    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    area = win.chat_scroll_area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(690, 650)
    container = win.chat_container = QWidget()
    win.chat_layout = ChatMessageLayout(container, area)
    area.setWidget(container)
    win._batch_placeholders = {}
    win._message_batch = []
    win._virtual_scroll_buffer = 1
    win._incremental_visible_batch_count = 8
    for i in range(1800):
        win._install_batch_placeholder(i, 110, i)
    area.show()
    qapp.processEvents()
    bar = area.verticalScrollBar()
    assert bar.maximum() > 0
    intervals = set()
    for measure in (win._scan_chat_layout_once, win._viewport_batch_range):
        samples = []
        for i in range(85):
            bar.setValue(round(bar.maximum() * i / 84))
            qapp.processEvents()
            start = perf_counter()
            result = measure()
            if i >= 5:
                samples.append((perf_counter() - start) * 1000)
            interval = result["rng"] if isinstance(result, dict) else result
            assert interval is not None
            intervals.add(interval)
        print(f"{measure.__name__} 中位 {median(samples):.3f} ms，P95 {sorted(samples)[75]:.3f} ms")
    assert len(intervals) >= 80


def test_recycle_settled_cards_in_slices(qapp, history_window):  # noqa: F811
    win = history_window
    win._schedule_restore_continuation = lambda: None
    win._try_detach_card_viewer = lambda *args, **kwargs: False
    bar = win.chat_scroll_area.verticalScrollBar()
    bar.setValue(bar.maximum())
    qapp.processEvents()
    before = bar.maximum()
    samples = []
    counts = []
    while sum(counts) < 24:
        start = perf_counter()
        count = win._recycle_outside_buffer(24, 30, (28, 29))
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        samples.append((perf_counter() - start) * 1000)
        assert 0 < count <= 6
        counts.append(count)
        assert bar.maximum() == before
    assert sum(counts) == 24 and len(win._batch_placeholders) == 24
    print(f"回收 24 张，分 {len(counts)} 拍，最慢 {max(samples):.2f} ms，合计 {sum(samples):.2f} ms")


def test_model_list_query_and_sort(model_list_js, qtbot):  # noqa: F811
    js = model_list_js
    js("""
        window.__setModels(Array.from({length:80}, (_,i) => ({
            name:'DriFox-测试模型-'+i+'-long-name-'.repeat(7)+i,
            enabled:i%3!==0, meta:'128K'
        })));
        window.modelList = document.querySelector('.models-list');
        window.firstLabel = document.querySelector('.model-name');
        window.keyword = '';
    """)
    for action, code in (
        (
            "高亮",
            """
            window.keyword = window.keyword ? '' : 'DriFox';
            for (const n of modelList.querySelectorAll('.model-name')) n.setAttribute('data-query', window.keyword);
            fitAll(modelList);
        """,
        ),
        ("筛选", "document.querySelector('.models-toggle').click()"),
        ("排序", "document.querySelector('.model-head-name').click()"),
    ):
        samples = []
        for _ in range(8):
            sample = js(
                "(()=>{const t=performance.now();" + code + ";document.body.offsetHeight;return performance.now()-t})()"
            )
            samples.append(sample)
            qtbot.wait(50)
        assert js("rows().length === 80 && firstLabel.isConnected")
        print(f"80 个长名称模型{action}，中位 {median(samples):.2f} ms，最慢 {max(samples):.2f} ms")
