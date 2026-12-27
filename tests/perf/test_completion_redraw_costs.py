"""补全从更改查询到首张离屏图，含搜索、绑定、布局和绘制。"""

from itertools import cycle

import pytest
from PyQt5.QtWidgets import QVBoxLayout, QWidget

from plugins.qt_frontend.widgets.cards.floating.command_card import CommandCard
from plugins.qt_frontend.widgets.cards.floating.file_mention_card import FileMentionCard
from tests.perf.test_ui_interactions import _sample

pytestmark = pytest.mark.perf


def test_command_typing(qapp, qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(720, 550)
    card = CommandCard()
    QVBoxLayout(host).addWidget(card)
    card._all_items = [
        dict(type=kind, name=f"{kind}-{i:04d}", description="查询历史记录并预览 " + "项目摘要" * 10)
        for kind in ("command", "skill", "agent")
        for i in range(1000)
    ]
    host.show()
    card.show()
    queries = cycle(("历史", "历史&摘要", "查询|项目"))

    def search():
        card.load_items(next(queries))
        assert len(card._filtered_items) == 3000
        assert not card.grab().isNull()

    _sample("3000 条命令含描述", search, qapp, rounds=18)
    card.dismiss()


def test_file_refine_and_backspace(qapp, qtbot, monkeypatch):
    card = FileMentionCard()
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
    monkeypatch.setattr(card, "_collect_session_items", lambda: [])
    card._file_cache = [
        dict(type="file", name=f"demo-{i:04d}.py", path=f"/src/{i}", relative_path=f"src/demo-{i:04d}.py")
        for i in range(2000)
    ]
    card.resize(580, 320)
    card.show()

    def search(query):
        card.load_items(query)
        card._flush_pending_filter()
        assert not card.grab().isNull()

    def cycle_terms():
        search("demo-0002.py")
        assert len(card._item_widgets) == 2
        search("demo-")
        assert len(card._filtered_items) == 2001

    _sample("2000 个文件收窄至一项再退格", cycle_terms, qapp, rounds=16)
    terms = cycle(("demo", "dem"))
    _sample("同一屏文件切换高亮", lambda: search(next(terms)), qapp, rounds=16)
