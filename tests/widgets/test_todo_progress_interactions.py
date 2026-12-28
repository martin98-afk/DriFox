"""长清单、同名任务和分批创建中切换数据的回归。"""

from importlib import import_module

import pytest
from PyQt5.QtWidgets import QFrame, QVBoxLayout, QWidget

module = import_module("plugins.system-core.ui.todo_panel")


@pytest.fixture
def panel(qtbot):
    owner = QWidget()
    qtbot.addWidget(owner)
    widget = module.InlineTodoPanel(owner)
    QVBoxLayout(owner).addWidget(widget)
    owner.resize(500, 300)
    owner.show()
    widget.set_tabbed(True)
    # qtbot 只持有弱引用，保留父窗口直到子控件的交互结束。
    yield widget


def _rows(layout):
    return [layout.itemAt(i).widget() for i in range(layout.count())]


def test_hidden_items_keep_progress_and_latest_data(panel):
    tasks = [dict(content=f"第 {i} 项") for i in range(10)]
    panel.update_todos(tasks)
    original = _rows(panel._list_layout)
    assert len(original) == 3 and panel._more.text() == "展开其余 7 项任务"
    tasks[6]["status"] = "completed"
    panel.update_todos(tasks)
    assert _rows(panel._list_layout) == original
    assert panel.inline_tab()["count"] == "1/10"
    panel._more.click()
    assert _rows(panel._list_layout)[:3] == original
    assert _rows(panel._list_layout)[6].property("status") == "completed"
    panel._more.click()
    assert len(panel.findChildren(QFrame, "taskItem")) == 3
    panel.set_tabbed(False)
    panel._set_collapsed(False)
    assert panel._more.isHidden()
    assert all(row.isVisible() for row in _rows(panel._list_layout))


def test_duplicate_tasks_move_independently_and_keep_spinner(panel):
    tasks = [dict(content=name) for name in ("甲", "乙", "甲")]
    active = dict(content="执行", status="in_progress")
    panel.update_todos([active, *tasks])
    panel._more.click()
    a, b, c = _rows(panel._list_layout)
    spinner = _rows(panel._running_layout)[0]
    panel.update_todos([tasks[1], active, tasks[0], tasks[2]])
    assert _rows(panel._list_layout) == [b, a, c] and a is not c
    assert _rows(panel._running_layout) == [spinner]
    panel.update_todos([tasks[1], tasks[0]])
    assert _rows(panel._list_layout) == [b, a]
    assert panel._running_wrap.isHidden() and panel._more.isHidden()
    assert panel.findChild(QWidget, "taskSpinner") is None


def test_replace_or_hide_tasks_during_expansion(panel, monkeypatch, qtbot):
    clock = iter(range(10000))
    monkeypatch.setattr(module, "perf_counter", lambda: next(clock))
    tasks = [dict(content=f"任务 {i}") for i in range(60)]
    panel.update_todos(tasks)
    panel._more.click()
    assert 3 < panel._list_layout.count() < len(tasks) and panel._row_timer.isActive()
    panel.hide()
    qtbot.waitUntil(lambda: not panel._row_timer.isActive())
    assert panel._list_layout.count() < len(tasks)
    panel.show()
    qtbot.waitUntil(lambda: panel._list_layout.count() == len(tasks))
    panel._more.click()
    panel._more.click()
    panel.update_todos([dict(content="新任务", status="in_progress")])
    assert not panel._row_timer.isActive()
    assert panel._list_layout.count() == 0 and panel._running_layout.count() == 1
    assert not panel._more.isChecked()
    panel.update_todos([])
    assert panel.isHidden() and panel.inline_tab() is None
    assert not panel.findChildren(QFrame, "taskItem")
