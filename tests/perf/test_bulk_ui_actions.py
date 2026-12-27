"""长会话查找、切换高亮和模型候选的同步开销，按相同数据交替操作。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtWidgets import QScrollArea, QTextEdit

from plugins.qt_frontend.widgets.message_search import collect_message_search_hits, highlight_user_text
from plugins.qt_frontend.widgets.model_list_edit_dialog import ModelListEditorWidget

pytestmark = pytest.mark.perf


def _measure(label, action, qapp, rounds=16):
    samples = []
    for _ in range(rounds + 2):
        qapp.processEvents()
        start = perf_counter()
        action()
        samples.append(1000 * (perf_counter() - start))
    times = sorted(samples[2:])
    print(f"{label} 中位 {median(times):.3f} ms  P95 {times[round((rounds - 1) * 0.95)]:.3f} ms")


def test_search_history(qapp):
    batches = [[{"content": f"第 {i} 组" + "项目构建 🐾 Python 3.14，运行结果正常。\n" * 800}] for i in range(120)]

    def search():
        result = collect_message_search_hits(batches, "结果")
        assert len(result) == 96000 and result[-1] == (119, 0, 799)

    _measure("120 批混排历史查找", search, qapp)


def test_user_find_revisit(qapp, qtbot):
    edit = QTextEdit()
    qtbot.addWidget(edit)
    edit.setPlainText("🐾 log " * 50000)

    def visit():
        assert highlight_user_text(edit, "log", -1) == 50000
        assert highlight_user_text(edit, "log", 49999) == 50000

    _measure("5 万处匹配，切出再返回用户消息", visit, qapp)


def test_candidate_operations(qapp, qtbot, monkeypatch):
    from plugins.qt_frontend.utils.design_tokens import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    area = QScrollArea()
    qtbot.addWidget(area)
    area.setWidgetResizable(True)
    area.resize(780, 510)
    editor = ModelListEditorWidget(["existing"])
    area.setWidget(editor)
    editor.set_candidate_models([f"candidate-{i}" for i in range(4000)])
    area.show()
    editor._toggle_candidates()

    def toggle():
        editor._toggle_candidates()
        editor._toggle_candidates()
        area.grab()

    _measure("4000 项候选收起后重开", toggle, qapp)
    _measure("4000 项候选逐条加回", lambda: editor._restore_candidate(editor.candidateList.item(0)), qapp)
    assert editor.candidateList.count() == 3982


def test_restore_all_candidates(qtbot, qapp):
    names = [f"candidate-{i}" for i in range(4000)]
    samples = []
    for _ in range(7):
        area = QScrollArea()
        qtbot.addWidget(area)
        area.setWidgetResizable(True)
        area.resize(780, 510)
        editor = ModelListEditorWidget(["current"])
        area.setWidget(editor)
        editor.set_candidate_models(names)
        area.show()
        qapp.processEvents()
        start = perf_counter()
        editor.candidate_add_all.click()
        area.grab()
        samples.append(1000 * (perf_counter() - start))
        assert editor.get_models() == [*names, "current"] and not editor.get_candidate_models()
        area.close()
        area.deleteLater()
    print(f"4000 项全部加回含绘制 中位 {median(samples[1:]):.3f} ms  最慢 {max(samples[1:]):.3f} ms")
