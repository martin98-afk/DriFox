"""离屏交互对照。用真实控件测同步工作，不把等待时间当作绘制时间。"""

from statistics import median
from time import perf_counter
from types import SimpleNamespace

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PyQt5.QtGui import QTextDocument
from PyQt5.QtWidgets import QSplitter, QVBoxLayout, QWidget

pytestmark = pytest.mark.perf


def _report(name, samples):
    print(f"{name} 中位 {median(samples[1:]):.3f} ms，最慢 {max(samples[1:]):.3f} ms")


@pytest.mark.parametrize("count", [4, 24])
def test_splitter_pointer_motion(qapp, qtbot, count):
    from plugins.qt_frontend.widgets.splitter_corners import SplitterCornerController

    window = QWidget()
    qtbot.addWidget(window)
    window.resize(1200, 800)
    for i in range(count):
        splitter = QSplitter(Qt.Orientation.Horizontal if i % 2 else Qt.Orientation.Vertical, window)
        splitter.setGeometry(i % 6 * 200, i // 6 * 200, 200, 200)
        splitter.addWidget(QWidget())
        splitter.addWidget(QWidget())
    window.show()
    qapp.processEvents()
    controller = SplitterCornerController(window)
    points = [window.mapToGlobal(QPoint(10 * i, 50)) for i in range(120)]
    samples = []
    try:
        for _ in range(10):
            start = perf_counter()
            results = [controller._find_corner(window, point) for point in points]
            samples.append((perf_counter() - start) * 1000)
            assert not any(results)
        _report(f"{count} 个分栏，120 次指针移动", samples)
    finally:
        controller.stop()


def test_history_text_cycle(qapp, qtbot):
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow as Window
    from plugins.qt_frontend.widgets.message_card import MessageCard

    host = QWidget()
    qtbot.addWidget(host)
    host.setStyleSheet("QWidget { background: transparent; }")
    layout = host.chat_layout = QVBoxLayout(host)
    host._pending_lazy_cards = []
    host._save_session_reading_position = lambda: None
    host._take_chat_widgets = lambda: Window._take_chat_widgets(host)
    host._is_widget_alive = lambda w: not sip.isdeleted(w)
    host._cleanup_session_card_cache = lambda: None
    host._flush_deleted_chat_widgets = Window._flush_deleted_chat_widgets
    host.session_manager = SimpleNamespace(get_current_session=lambda: None)
    host.show()
    builds, releases = [], []
    for _ in range(11):
        start = perf_counter()
        cards = []
        for i in range(16):
            card = MessageCard("user", parent=host, animate_entry=False)
            card.append_text(f"第 {i} 个问题，简述最近一次提交的改动。")
            card.finish_streaming(history=True)
            layout.addWidget(card)
            card.show()
            cards.append(card)
        builds.append((perf_counter() - start) * 1000)
        qapp.processEvents()
        start = perf_counter()
        Window._cache_current_session_cards(host)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        releases.append((perf_counter() - start) * 1000)
        assert not layout.count() and all(sip.isdeleted(card) for card in cards)
        qapp.processEvents()
    _report("16 个用户气泡创建和显示", builds)
    _report("16 个用户气泡移除和销毁", releases)


def test_backward_search(qapp):
    from plugins.qt_frontend.widgets.message_search import _UserMatchWindow

    doc = QTextDocument()
    doc.setPlainText("🐾 结论 " * 120000)
    samples = []
    for _ in range(11):
        start = perf_counter()
        window = _UserMatchWindow.build(doc, "结论", 119999)
        samples.append((perf_counter() - start) * 1000)
        assert window.total == 120000 and window.selections[-1].cursor.selectedText() == "结论"
    _report("12 万处匹配，构造末尾高亮选区", samples)


def test_settings_nav(qapp, qtbot):
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.resize(1050, 690)
    card.show()
    qapp.processEvents()
    samples = []
    for _ in range(15):
        start = perf_counter()
        for key in ("common", "appearance", "provider", "personal") * 10:
            card._current_tab = key
            card._update_nav_styles()
        samples.append((perf_counter() - start) * 1000)
        qapp.processEvents()
    _report("40 次设置导航选中态更新", samples)
