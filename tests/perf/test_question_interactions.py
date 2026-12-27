"""提问卡的单选切换、翻页与自定义答案输入。"""

from statistics import median
from time import perf_counter_ns

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent

from plugins.qt_frontend.widgets.cards.floating.question_floating_widget import QuestionFloatingWidget

pytestmark = pytest.mark.perf


def test_repeated_answer_edits(qapp, qtbot):
    panel = QuestionFloatingWidget()
    qtbot.addWidget(panel)
    panel.resize(620, 960)
    panel.show_question(
        [
            {
                "question": f"问题 {n}",
                "options": [{"label": f"选择 {i}", "description": "检查工作区和历史消息。"} for i in range(9)],
            }
            for n in range(2)
        ]
    )
    panel.show()
    qapp.processEvents()

    def measure(label, action):
        values = []
        for i in range(23):
            start = perf_counter_ns()
            action(i)
            qapp.processEvents()
            values.append((perf_counter_ns() - start) / 1e6)
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        times = sorted(values[3:])
        print(f"提问卡{label} 中位 {median(times):.3f} ms  P95 {times[-2]:.3f} ms")

    measure("九项轮选", lambda i: panel._select_option_by_digit(i % 9 + 1))
    assert panel._get_selected_options()[0]["label"] == "选择 4"
    measure("前后翻页", lambda i: panel._on_back() if i % 2 else panel._on_next())
    assert panel._current_index == 1
    edit = panel._custom_input_widget._text_edit

    def type_text(_):
        for char in "这是一行自定义回答":
            edit.insertPlainText(char)

    measure("连续输入", type_text)
    assert panel._get_custom_input_text() == "这是一行自定义回答" * 23
