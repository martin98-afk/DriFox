"""文件补全的视口移动与方向键导航。包含首张离屏图，复用同一批文件。"""

import pytest

from plugins.qt_frontend.widgets.cards.floating.file_mention_card import ITEM_HEIGHT, FileMentionCard
from tests.perf.test_ui_interactions import _sample

pytestmark = pytest.mark.perf


def test_file_navigation(qapp, qtbot, monkeypatch):
    card = FileMentionCard()
    qtbot.addWidget(card)
    card.resize(590, 420)
    monkeypatch.setattr(card, "_collect_mention_items", lambda: [])
    monkeypatch.setattr(card, "_collect_session_items", lambda: [])
    card._file_cache = [
        dict(type="file", name=f"model_{i:05}.py", path=f"/src/{i}", relative_path=f"项目/src/model_{i:05}.py")
        for i in range(1500)
    ]
    card.show()
    card.load_items("model")
    card._flush_pending_filter()
    qapp.processEvents()
    bar = card._scroll_area.verticalScrollBar()
    assert bar is not None

    def move():
        for _ in range(24):
            card.select_next()
        assert card._selected_index == 25
        assert not card.grab().isNull()
        for _ in range(24):
            card.select_prev()
        assert card._selected_index == 1
        assert not card.grab().isNull()

    def scroll():
        for offset in range(48):
            bar.setValue(ITEM_HEIGHT * 200 + (offset % 16) * 7)
        assert not card.grab().isNull()

    _sample("1500 个文件往返 48 行含两次抓图", move, qapp, rounds=25)
    _sample("1500 个文件小步滚动 48 次含一次抓图", scroll, qapp, rounds=25)
