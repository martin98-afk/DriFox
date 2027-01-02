"""与轻列表同一输入探针，使用 50 轮合成历史的真实主窗口。"""

import pytest

from tests.ui.test_scroll_stability import chat  # noqa: F401
from tests.utils.wheel_probe import replay


@pytest.mark.ui
@pytest.mark.stress
def test_chat_notches(chat, qtbot):  # noqa: F811
    area = chat.chat_scroll_area
    report = replay(area, qtbot, "chat")
    assert report["changes"] > report["count"]
    assert area._drifox_fast_wheel_filter._anim_bar is None
    assert not chat._should_follow_bottom()
    assert report["bottom_relative_error"] == 0, report
