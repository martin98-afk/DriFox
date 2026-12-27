"""原生设置和输入补全的交互成本。比较时使用相同控件尺寸与数据。"""

from statistics import median
from time import perf_counter

import pytest
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtWidgets import QScrollArea, QVBoxLayout, QWidget

from plugins.qt_frontend.widgets.cards.floating.command_card import CommandCard
from plugins.qt_frontend.widgets.model_list_edit_dialog import ModelListEditorWidget, _ModelRowWidget

pytestmark = pytest.mark.perf


def _report(key, samples):
    samples = sorted(samples[2:])
    print(f"{key} 中位 {median(samples):.2f} ms  P95 {samples[round(0.95 * (len(samples) - 1))]:.2f} ms")


def _settle(editor, qapp):
    qapp.processEvents()
    deadline = perf_counter() + 3
    while editor._row_build_timer.isActive() or editor.listWidget.viewport().visibleRegion().isEmpty():
        assert perf_counter() < deadline, "模型列表未能在 3 秒内完成布局和建行"
        qapp.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    view = editor.listWidget
    rect = view.viewport().visibleRegion().boundingRect()
    assert not rect.isEmpty()
    # 防止把只画出占位文字的帧当成控件就绪。
    for y in range(rect.top(), rect.bottom() + 1, 24):
        item = view.itemAt(rect.center().x(), y)
        assert item is None or view.itemWidget(item) is not None


def test_model_editor_reload_scroll(qapp, qtbot):
    viewport = QScrollArea()
    qtbot.addWidget(viewport)
    viewport.setWidgetResizable(True)
    viewport.resize(920, 475)
    names = [f"示例模型-{i:04}" for i in range(1000)]
    editor = ModelListEditorWidget(names)
    viewport.setWidget(editor)
    viewport.show()

    times, ready = [], []
    for _ in range(14):
        _settle(editor, qapp)
        start = perf_counter()
        editor.set_models(names)
        times.append(1000 * (perf_counter() - start))
        _settle(editor, qapp)
        viewport.grab()
        ready.append(1000 * (perf_counter() - start))
    _report("1000 个模型重新装载", times)
    _report("重载至首屏可用含抓图", ready)
    _settle(editor, qapp)
    bar = viewport.verticalScrollBar()
    times = []
    for screen in range(48):
        start = perf_counter()
        bar.setValue(round(bar.maximum() * screen / 47))
        _settle(editor, qapp)
        viewport.grab()
        times.append(1000 * (perf_counter() - start))
    _report("跳转至新视口并等待控件就绪", times)
    print("挂载模型行", len(editor.findChildren(_ModelRowWidget)), "子控件", len(editor.findChildren(QWidget)))
    assert editor._row_of(names[-1]) is not None
    assert editor.get_models() == names


def test_model_editor_bulk_changes(qapp, qtbot):
    viewport = QScrollArea()
    qtbot.addWidget(viewport)
    viewport.setWidgetResizable(True)
    viewport.resize(920, 475)
    names = [f"示例模型-{i:04}" for i in range(1000)]
    extra = [f"新增模型-{i:04}" for i in range(1000)]
    editor = ModelListEditorWidget(names)
    viewport.setWidget(editor)
    viewport.show()
    add, ready, remove = [], [], []
    for _ in range(14):
        editor.set_models(names)
        _settle(editor, qapp)
        start = perf_counter()
        assert editor.add_models(extra) == len(extra)
        add.append(1000 * (perf_counter() - start))
        _settle(editor, qapp)
        viewport.grab()
        ready.append(1000 * (perf_counter() - start))
        assert editor.get_models() == extra + names
        start = perf_counter()
        editor._remove_names(extra)
        remove.append(1000 * (perf_counter() - start))
        assert editor.get_models() == names
    _report("已有 1000 个模型，批量添加 1000 个", add)
    _report("批量添加至首屏可用含抓图", ready)
    _report("从 2000 个模型批量移除 1000 个", remove)


def test_command_filter(qapp, qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.cards.floating import command_card

    monkeypatch.setattr(command_card, "get_pinned_keys", set)
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(760, 550)
    card = CommandCard()
    QVBoxLayout(host).addWidget(card)
    card._all_items = [
        dict(type=t, name=f"{t}-{i:04d}", description="查询项目历史记录与当前工作目录中的文档")
        for t in ("command", "skill", "agent")
        for i in range(3000)
    ]
    host.show()
    card.show()
    samples = {key: [] for key in ("", "00", "00&项目|012", "项目")}
    for _ in range(14):
        for key in samples:
            qapp.processEvents()
            start = perf_counter()
            card.load_items(key, incremental=True)
            card.grab()
            samples[key].append(1000 * (perf_counter() - start))
            assert card._filtered_items
        assert len(card._filtered_items) == 9000
    for key, times in samples.items():
        _report(f"9000 条命令筛选 {key!r}", times)
    card.dismiss()
