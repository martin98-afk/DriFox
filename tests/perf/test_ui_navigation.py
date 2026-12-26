"""离屏计时包含控件的同步操作，不包含下一帧绘制。"""

import pytest
from PyQt5.QtWidgets import QScrollArea

from tests.perf.test_ui_interactions import _sample

pytestmark = pytest.mark.perf


def test_project_tree_updates(qapp, qtbot):
    from app.widgets.workspace_tree import KIND_PROJECT, KIND_SESSION, TreeNodeSpec, WorkspaceTree

    tree = WorkspaceTree()
    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(300, 600)
    area.setWidgetResizable(True)
    area.setWidget(tree)
    specs = [TreeNodeSpec("P", KIND_PROJECT, "项目", expanded_by_default=True, is_project=True)]
    specs.extend(
        TreeNodeSpec(str(i), KIND_SESSION, f"第 {i} 个会话", indent=16, record={"id": i}) for i in range(160)
    )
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
    assert len(tree._rows) == 160
    assert tree._rows["0"]._sub.text() == "字" * 45


def test_file_completion_navigation(qapp, qtbot, monkeypatch):
    from app.widgets.cards.floating.file_mention_card import FileMentionCard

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

    for query in ("comp", "cmp", "src&py|test"):
        _sample("2 万文件搜索 " + query, lambda: search(query), qapp, rounds=12)
        assert len(card._filtered_items) >= 20000
    card._do_filter_and_render()
    qapp.processEvents()
    _sample("提及键盘往返", lambda: (card.select_next(), card.select_prev()), qapp, rounds=60)
    assert card._selected_index == 1
