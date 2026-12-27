"""侧栏分隔线随主题切换，保留左右缩进和上下间距。"""

from unittest.mock import patch

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QImage
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.utils.design_tokens import Colors
from plugins.qt_frontend.widgets import tab_panel


@pytest.fixture
def panel(qtbot, monkeypatch):
    with patch("plugins.integrations.sync.config_sync.ConfigSyncService.resume_if_bound"):
        panel = tab_panel.TabPanel()
    qtbot.addWidget(panel)
    panel.set_mode("list", persist=False)
    # 通过常驻区真实的混合排序路径创建置顶分隔线。
    entries = [
        dict(kind="card", key=name, title=name, plugin_name=name, priority=0, badge=None) for name in ("pin", "other")
    ]
    snapshot = dict(pinned=["pin"], entries=entries, system=entries, custom=[])
    monkeypatch.setattr(tab_panel, "_collect_sidebar_entries", lambda pm: snapshot)
    panel.refresh_ui_plugins()
    return panel


@pytest.mark.parametrize(
    "name,top,bottom,inset",
    [("_separator", 0, 0, 14), ("_plugin_separator_2", 0, 2, 14), ("_plugin_divider", 4, 2, 11)],
)
def test_divider_tracks_theme_and_insets(panel, monkeypatch, name, top, bottom, inset):
    for value in ("#25394a", "#c5e1f3"):
        monkeypatch.setattr(Colors, "DIVIDER_COLOR", value)
        panel.refresh_style()
        line = getattr(panel, name)
        assert line.height() == top + 1 + bottom
        line.setFixedWidth(100)
        image = QImage(line.size(), QImage.Format_ARGB32_Premultiplied)
        image.fill(Qt.transparent)
        line.render(image, flags=QWidget.DrawChildren)
        expected = QColor(value).rgba()
        for y in range(image.height()):
            for x in range(image.width()):
                on_line = y == top and inset <= x < image.width() - inset
                assert image.pixel(x, y) == (expected if on_line else 0), (name, x, y)
