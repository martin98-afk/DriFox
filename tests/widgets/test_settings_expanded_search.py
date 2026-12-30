"""折叠设置展开时，定位回调可能比新高度更早送达。"""

import pytest
from PyQt5.QtCore import QPoint
from PyQt5.QtWidgets import QScrollArea

from plugins.qt_frontend.widgets.cards.settings.web_settings_page import SettingsWebPage
from plugins.qt_frontend.widgets.servo_view import servo_host_path


@pytest.mark.skipif(servo_host_path() is None, reason="需要本地 Servo 宿主")
def test_reveal_waits_for_expanded_height(qtbot, monkeypatch):
    def rows(start):
        return [{"type": "switch", "key": f"k{i}", "title": f"选项 {i}"} for i in range(start, start + 12)]

    schema = {"sections": [{"rows": rows(0)}, {"title": "更多", "collapsed": True, "rows": rows(12)}]}
    area = QScrollArea()
    qtbot.addWidget(area)
    area.resize(740, 410)
    page = SettingsWebPage(schema, values_provider=dict, writers={}, defer_load=True)
    area.setWidgetResizable(True)
    area.setWidget(page)
    area.show()
    qtbot.waitUntil(lambda: area.verticalScrollBar().maximum() > 0 and not page._waiting_for_content, timeout=10000)
    height = page._committed_height
    # 保留真实页面展开和定位回调，只把新高度回执压到定位回调之后。
    delayed = []
    barrier = []
    with monkeypatch.context() as patch:
        patch.setattr(page, "commit_height", delayed.append)
        page.reveal_setting("k20")
        page._view.runJavaScript("document.querySelector('.search-target')?.dataset.setting", barrier.append)
        qtbot.waitUntil(lambda: bool(barrier) and any(h > height for h in delayed))
        assert barrier == ["k20"]
        assert page._search_target == "k20"
        assert area.verticalScrollBar().value() == 0

    page.commit_height(max(delayed))
    qtbot.waitUntil(lambda: not page._search_target)
    positions = []
    page._view.runJavaScript(
        """(() => {
            const row = document.querySelector('.search-target').getBoundingClientRect();
            return [row.top, row.bottom];
        })()""",
        positions.append,
    )
    qtbot.waitUntil(lambda: bool(positions))
    top, bottom = positions[0]
    offset = page.mapTo(area.viewport(), QPoint()).y()
    assert 0 <= top + offset < bottom + offset <= area.viewport().height()
