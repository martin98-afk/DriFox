"""回复面板的连续交互与含大量代码块的正文转换。"""

from statistics import median
from time import perf_counter_ns
from types import SimpleNamespace

import pytest
from PyQt5.QtWidgets import QLabel

pytestmark = pytest.mark.perf


def _measure(label, action, rounds=30):
    samples = []
    for i in range(rounds + 2):
        start = perf_counter_ns()
        action(i)
        if i >= 2:
            samples.append((perf_counter_ns() - start) / 1e6)
    print(f"{label} P50 {median(samples):.3f} ms  P95 {sorted(samples)[round(0.95 * (rounds - 1))]:.3f} ms")


def test_panel_actions(qapp, qtbot, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations
    from plugins.qt_frontend.widgets import reply_panels

    class Panel(QLabel):
        def set_tabbed(self, value):
            pass

        def inline_tab(self):
            return dict(title=self.text(), count="12", summary="12 项", icon="todo", live=True)

    monkeypatch.setattr(Animations, "motion_enabled", staticmethod(lambda: False))
    monkeypatch.setattr(reply_panels, "base_state", SimpleNamespace(get=lambda key: {}, set=lambda *args: None))
    group = reply_panels.ReplyPanels(None)
    qtbot.addWidget(group)
    names = ["任务", "成果", "更改", "子代理"]
    for index, name in enumerate(names):
        panel = Panel(name)
        panel.setProperty("inlinePanelOrder", index)
        group.add(name, panel)
    group.resize(640, 90)
    group.show()
    qapp.processEvents()

    def select(i):
        name = names[i % len(names)]
        group.tabs[name].click()
        group.grab()
        assert group.active == name and group.pages[name].isVisible()

    def flatten(i):
        group.flatten.click()
        group.grab()
        assert group.flat == (i % 2 == 0)

    _measure("切换回复标签含绘制", select)
    _measure("铺平和还原含绘制", flatten)
    _measure("相同状态同步 100 次", lambda _: [group.sync() for _ in range(100)])


def test_dense_code_fences(qapp):
    from plugins.qt_frontend.widgets.render.block_render import _thread_markdown

    md = _thread_markdown()
    text = "".join(f"第 {i} 段\n\n```python\nprint({i})\n```\n\n" for i in range(2400))

    def convert(i):
        html = md.reset().convert(text + str(i))
        assert html.count("<pre>") == 2400 and html.endswith(f"<p>{i}</p>")

    _measure("2400 段代码 Markdown 转换", convert, 9)


def test_long_history_resize(qapp, qtbot, monkeypatch):
    from PyQt5.QtWidgets import QScrollArea, QWidget

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow, ResizeOrchestrator
    from plugins.qt_frontend.widgets.message_card import MessageCard
    from plugins.qt_frontend.widgets.modules.chat_area_module import ChatMessageLayout

    win = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    area = win.chat_scroll_area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(690, 650)
    container = win.chat_container = QWidget()
    layout = win.chat_layout = ChatMessageLayout(container, area)
    area.setWidget(container)
    card = MessageCard(role="user")
    layout.addWidget(card)
    for _ in range(1800):
        placeholder = QWidget()
        placeholder.setFixedHeight(110)
        layout.addWidget(placeholder)
    area.show()
    qapp.processEvents()
    calls = []
    monkeypatch.setattr(card, "sync_width", lambda target_width: calls.append(target_width))
    monkeypatch.setattr(ResizeOrchestrator, "get_instance", lambda: SimpleNamespace(is_current=lambda _: True))

    def resize(i):
        area.resize(690 + (i % 2) * 80, 650)
        win._do_debounced_resize()

    _measure("1800 个占位行改宽与视口同步", resize)
    assert len(calls) == 32 and len(set(calls)) == 2
