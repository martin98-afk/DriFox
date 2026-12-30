"""文件补全跨组往返与目录路径条渲染，计时包含两次 Qt 离屏抓图。"""

import pytest

from plugins.qt_frontend.widgets.cards.floating.file_mention_card import FileMentionCard
from tests.perf.test_ui_interactions import _sample

pytestmark = pytest.mark.perf


@pytest.mark.parametrize("budget", [None, 286])
def test_group_round_trip(qtbot, qapp, budget):
    card = FileMentionCard()
    qtbot.addWidget(card)
    card.resize(590, 320)
    card.set_completion_budget(budget)
    card._file_cache = [
        dict(type="file", name=f"m{i}.py", relative_path=f"src/m{i}.py", path=f"/{i}") for i in range(3000)
    ]
    card._collect_session_items = lambda: [
        dict(type="session", name=f"m任务{i}", relative_path=f"历史{i}", path=f"session://{i}") for i in range(300)
    ]
    card._collect_mention_items = lambda: [
        dict(type="mention", name=f"m助手{i}", relative_path=f"助手{i}", path=f"mention://{i}") for i in range(200)
    ]
    card.show_card()
    card.load_items("m")
    card._flush_pending_filter()
    qapp.processEvents()

    def jump():
        for direction in (1, -1):
            assert card.select_group(direction)
            assert not card.grab().isNull()

    def crumbs():
        for path in ("src/Qt/聊天/input/弹框/tool/config", "src/Qt/聊天/input/弹框/tool"):
            card._browse_rel = path
            card._update_breadcrumb()
            card._crumb_layout.activate()
            assert not card._breadcrumb_bar.grab().isNull()

    _sample(f"3500 条结果跨组往返，限高 {budget}", jump, qapp, rounds=20)
    if budget is None:
        _sample("七级目录路径条进入再返回", crumbs, qapp, rounds=20)
