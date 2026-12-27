"""离屏交互耗时。项目树和提及只计同步操作，模型列表另计首屏挂载与绘制。"""

from itertools import cycle
from time import perf_counter

import pytest
from PyQt5.QtWidgets import QScrollArea

from tests.perf.test_ui_interactions import _sample

pytestmark = pytest.mark.perf


def test_project_tree_updates(qapp, qtbot):
    from plugins.qt_frontend.widgets.workspace_tree import KIND_PROJECT, KIND_SESSION, TreeNodeSpec, WorkspaceTree

    tree = WorkspaceTree()
    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(300, 600)
    area.setWidgetResizable(True)
    area.setWidget(tree)
    specs = [TreeNodeSpec("P", KIND_PROJECT, "项目", expanded_by_default=True, is_project=True)]
    specs.extend(TreeNodeSpec(str(i), KIND_SESSION, f"第 {i} 个会话", indent=16, record={"id": i}) for i in range(160))
    tree.rebuild(specs)
    area.show()
    qapp.processEvents()

    def update_preview():
        specs[1].subtitle += "字"
        tree.rebuild(specs)

    def toggle_project():
        tree._on_header_toggled("P")
        tree._on_header_toggled("P")

    _sample("侧栏更新一条摘要", update_preview, qapp)
    _sample("项目收起再展开", toggle_project, qapp, rounds=10)
    assert area.verticalScrollBar().maximum() + area.viewport().height() == 161 * 44
    print(f"挂载会话行 {len(tree._rows)}")
    assert tree._rows["0"]._sub._full_text == "字" * 45


def test_file_completion_navigation(qapp, qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.cards.floating.file_mention_card import FileMentionCard

    card = FileMentionCard()
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
    monkeypatch.setattr(card, "_collect_session_items", lambda: [])
    card._file_cache = [
        dict(type="file", name=f"component_{i}.py", path=f"/src/{i}", relative_path=f"src/component_{i}.py")
        for i in range(20000)
    ]
    card.resize(540, 300)
    card.show()

    def search(query):
        card.load_items(query)
        card._filter_timer.stop()

    # 交替等量命中的不同查询，避免测到重复输入同一个字符串的缓存命中。
    for query, alternate in (("comp", "nent"), ("cmp", "cpo"), ("src&py|test", "py&src|spec")):
        terms = cycle((query, alternate))
        _sample("2 万文件搜索 " + query, lambda: search(next(terms)), qapp, rounds=12)
        assert len(card._filtered_items) >= 20000
    card._do_filter_and_render()
    qapp.processEvents()
    _sample("提及键盘往返", lambda: (card.select_next(), card.select_prev()), qapp, rounds=60)
    assert card._selected_index == 1


def test_model_editor_visible_rows(qtbot):
    """模拟设置页的外层滚动，计入创建、Qt 布局、绘制和首屏建行定时器。"""
    from plugins.qt_frontend.widgets.model_list_edit_dialog import ModelListEditorWidget

    names = [f"model-{i:03d}" for i in range(240)]
    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(900, 450)
    area.setWidgetResizable(True)
    start = perf_counter()
    editor = ModelListEditorWidget(names)
    area.setWidget(editor)
    area.show()
    qtbot.waitUntil(lambda: not editor._row_build_timer.isActive())
    assert not area.grab().isNull()
    idle = perf_counter()
    mounted = len(names) - len(editor._pending_rows)
    bar = area.verticalScrollBar()
    bar.setValue(bar.maximum())
    qtbot.waitUntil(lambda: editor._row_of(names[-1]) is not None)
    assert not area.grab().isNull()
    end = perf_counter()
    print(f"模型首屏至空闲 {(idle - start) * 1000:.1f} ms  挂载 {mounted} 行  直达末行 {(end - idle) * 1000:.1f} ms")
    assert editor.get_models() == names
