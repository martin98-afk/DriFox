"""统计真实控件的同步处理时间。长会话只预览，绝不导出或上传。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent

pytestmark = pytest.mark.perf


def _measure(label, action, qapp, rounds=9):
    samples = []
    for _ in range(rounds + 1):
        qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        start = perf_counter_ns()
        action()
        samples.append((perf_counter_ns() - start) / 1e6)
    print(f"{label} 中位 {median(samples[1:]):.3f} ms  最大 {max(samples[1:]):.3f} ms")


def test_share_switching(qapp, qtbot):
    from plugins.qt_frontend.widgets.cards.floating.share_card import ShareCardContent

    card = ShareCardContent()
    qtbot.addWidget(card)
    card.resize(540, 300)
    messages = [
        {"role": "assistant", "timestamp": "2026-12-20 12:20:00", "content": f"第 {i} 组" + "界面测量 · 示例 " * 200}
        for i in range(2400)
    ]
    card.set_messages({"title": "前端交互", "messages": messages})
    card.show()
    card._preview_toggle.click()
    for fmt in ("json", "markdown"):

        def run(fmt=fmt):
            card._format_btns["html"].click()
            card._format_btns[fmt].click()
            assert len(card._preview_content.text()) == 401
            card.grab()

        _measure(f"2400 条消息从 HTML 切回 {fmt} 并抓图", run, qapp)


def test_activity_sync(qapp, qtbot):
    from plugins.conversation_engine.core.conversation.activity import ActivityRow, ActivityState
    from plugins.qt_frontend.widgets.activity_strip import ActivityStrip
    from plugins.qt_frontend.widgets.tab_panel import TabPanel

    panel = TabPanel()
    qtbot.addWidget(panel)
    panel.resize(270, 680)
    panel.show()
    strip = ActivityStrip(panel)
    rows = [ActivityRow(str(i), ActivityState.RUNNING, title=f"对话 {i}", project="项目甲") for i in range(40)]

    def load_and_clear():
        strip.sync(rows)
        assert panel._item_sids == strip.session_ids()
        strip.sync([])
        assert not panel._items

    _measure("侧栏挂载并清空 40 个活动会话", load_and_clear, qapp)
    strip.sync(rows)
    _measure("侧栏同内容同步", lambda: strip.sync(rows), qapp)


@pytest.mark.parametrize(
    ("body", "query"),
    [("🐾 结论 ", "结论"), ("LOG INFO ", "log"), ("🐾 log ", "log")],
)
def test_dense_user_search(qapp, qtbot, body, query):
    from PyQt5.QtWidgets import QTextEdit

    from plugins.qt_frontend.widgets.message_search import highlight_user_text

    edit = QTextEdit()
    qtbot.addWidget(edit)
    edit.setPlainText(body * 50000)

    def locate_first():
        highlight_user_text(edit, "", -1)
        assert highlight_user_text(edit, query, 0) == 50000
        assert len(edit.extraSelections()) == 256

    _measure(f"五万处 {body!r} 首次定位", locate_first, qapp)
