"""主题切换、提示框安装与冷启动，按同机前后对照使用。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QWidget

from app.widgets import simple_hover_tooltip as tips
from app.widgets.message_footer import FooterActions

pytestmark = pytest.mark.perf


def test_tooltip_refresh_cost(qtbot):
    bubbles = [tips.SimpleHoverTooltip() for _ in range(160)]
    for i, tip in enumerate(bubbles):
        qtbot.addWidget(tip)
        tip.set_text(f"第 {i} 条消息 · 模型配置与工具信息" * 6)
    samples = []
    for _ in range(33):
        start = perf_counter_ns()
        tips.refresh_all_tooltips()
        samples.append((perf_counter_ns() - start) / 1e6)
    print(f"160 个隐藏提示换肤 P50 {median(samples[3:]):.3f} ms  P95 {sorted(samples[3:])[28]:.3f} ms")


def test_footer_controls_cost(qapp):
    samples = []
    icon = QIcon()
    for _ in range(33):
        host = QWidget()
        start = perf_counter_ns()
        for i in range(25):
            actions = FooterActions(host)
            actions.add_button(icon, "复制")
            actions.add_button(icon, "从此条分支新对话")
        samples.append((perf_counter_ns() - start) / 1e6)
        host.deleteLater()
        QCoreApplication.sendPostedEvents(host, QEvent.DeferredDelete)
    print(f"25 行页脚构建 P50 {median(samples[3:]):.3f} ms  P95 {sorted(samples[3:])[28]:.3f} ms")
