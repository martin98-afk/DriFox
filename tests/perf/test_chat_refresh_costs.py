"""长回复首批协议识别和切换会话时的项目栏刷新。"""

from statistics import median
from time import perf_counter_ns

import pytest

from plugins.qt_frontend.widgets.message_card import MessageCard
from plugins.qt_frontend.widgets.project_tray import ProjectTray
from tests.perf.test_ui_interactions import _sample

pytestmark = pytest.mark.perf


def test_project_refresh(qapp, qtbot):
    tray = ProjectTray("工作台", lambda: ["工作台"], None)
    qtbot.addWidget(tray)
    tray.show()
    qapp.processEvents()
    _sample("同项目刷新", lambda: tray.refresh("工作台"), qapp)
    assert tray.handle.text() == "工作台"


@pytest.mark.parametrize("fenced", [False, True])
def test_long_reply_protocol(qapp, qtbot, fenced):
    card = MessageCard(role="assistant")
    qtbot.addWidget(card)
    prose = "普通中文正文，夹杂 emoji 🦊 与代码说明。\n" * 100
    source = (prose + ("~~~python\nprint('hello')\n~~~\n" if fenced else "")) * 200
    samples = []
    for _ in range(18):
        card._proto_state_reset()
        start = perf_counter_ns()
        state = card._proto_scan_chunk(card._proto_state, source)
        samples.append((perf_counter_ns() - start) / 1e6)
        assert not any(state[:3]) and not card._proto_state["fence_inside"]
    print(f"协议扫描 {len(source)} 字符 围栏={fenced} 中位 {median(samples[3:]):.3f} ms")
