"""测量交互路径的同步开销，输出中位与 P95，避免以机器负载作为功能断言。"""

from statistics import median
from time import perf_counter_ns

import pytest

from plugins.qt_frontend.utils.design_tokens import qcolor_from_token
from plugins.qt_frontend.widgets.card_render_core import _tail_before_unclosed_block
from plugins.qt_frontend.widgets.elided_label import _ElidedLabel

pytestmark = pytest.mark.perf


def _measure(label, action):
    action()
    samples = []
    for _ in range(25):
        start = perf_counter_ns()
        action()
        samples.append((perf_counter_ns() - start) / 1e6)
    print(f"{label} 中位 {median(samples):.3f} ms  P95 {sorted(samples)[-2]:.3f} ms")


def test_long_unclosed_tail(qapp):
    def cut():
        return _tail_before_unclosed_block("这是一个段落。" * 50000 + "<tool>未完成")

    assert cut() == "这是一个段落。" * 50000
    _measure("35 万字末尾工具块", cut)


def test_sidebar_layout_and_hover(qtbot, qapp, monkeypatch):
    from PyQt5.QtCore import QEvent

    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    title = "在工作区中搜索最近一周的会话记录 · DriFox 0123456" * 5
    labels = [_ElidedLabel(title + str(i), hover_scroll=True) for i in range(160)]
    for label in labels:
        qtbot.addWidget(label)
    _measure("160 行长标题重复测宽", lambda: [item.sizeHint() for item in labels])
    row = labels[0]
    row.resize(215, 32)
    row.show()
    qapp.processEvents()
    row.enterEvent(QEvent(QEvent.Enter))
    row._begin_scroll()
    assert row._is_scrolling()

    def paint():
        for step in range(20):
            row._scroll_offset = step * 4.5
            row.grab()

    _measure("悬停滚动绘制 20 帧", paint)
    row.hide()
    assert not row._is_scrolling()


def test_theme_color_reads():
    _measure("读取 1 万次相同主题值", lambda: [qcolor_from_token("rgba(10,30,100,0.5)") for _ in range(10000)])
