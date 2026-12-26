"""真实 @ 文件卡。工作线程装入大清单，再分别计同步查找和含绘制的目录导航。"""

from itertools import cycle

import pytest

from app.widgets.cards.floating import file_mention_card as mention
from tests.perf.test_ui_interactions import _sample

pytestmark = pytest.mark.perf


def test_large_workspace_directory_navigation(qapp, qtbot, tmp_path, monkeypatch):
    def item(path, kind="file"):
        return dict(type=kind, name=path.rsplit("/", 1)[-1], relative_path=path, path=f"/root/{path}")

    files = [item(name, "dir") for name in ("src", "tests", "docs")]
    for directory in ("src", "tests"):
        files.extend(item(f"{directory}/component_{i}.py") for i in range(32))
    files.extend(item(f"docs/component_{i}.md") for i in range(60000))
    monkeypatch.setattr(mention, "_scan_tree", lambda *args: (files, {}, set(), False))
    card = mention.FileMentionCard()
    qtbot.addWidget(card)
    card.resize(580, 320)
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
    monkeypatch.setattr(card, "_fetch_session_items", lambda project: [])
    card.show_card(str(tmp_path))
    qtbot.waitUntil(lambda: not card._cache_dirty)
    folders = cycle(("tests", "src"))

    def browse():
        folder = next(folders)
        card.show_card(str(tmp_path), folder.upper() + "/")
        card._flush_pending_filter()
        assert card._browse_rel == folder and len(card._filtered_items) == 33
        assert not card.grab().isNull()

    _sample("6 万文件切换子目录至首帧", browse, qapp, rounds=20)
    terms = cycle(("cmp", "cpo", "cnt", "cmt", "cme"))

    def search():
        card.load_items(next(terms))
        card._filter_timer.stop()
        assert len(card._filtered_items) == 60065

    _sample("6 万文件三字母模糊查询", search, qapp, rounds=20)
