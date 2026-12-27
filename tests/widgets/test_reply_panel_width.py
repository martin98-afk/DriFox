"""回复统计、标题和数量优先，窄屏隐藏的图标不占空间。"""

from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.reply_panels import ReplyPanels, _Tab


def test_change_stats_stay_visible_after_hiding_tab_icons(qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)
    panel = ReplyPanels(parent)
    for i, title in enumerate(("任务", "成果", "更改", "子代理")):
        tab = _Tab(panel.bar)
        tab.title.setText(title)
        tab.count.setText("1")
        tab.marker.hide()
        panel.bar.layout().insertWidget(i, tab)
        panel.tabs[title] = tab
        panel._data[title] = {}
    panel.summary.setText("+1129 −41")
    parent.resize(900, 60)
    panel.resize(700, 40)
    parent.show()
    panel.show()
    panel._fit()
    assert panel.summary.isVisible()
    for width in range(680, 240, -10):
        panel.resize(width, 40)
        if all(tab.icon_label.isHidden() for tab in panel.tabs.values()):
            break
    assert all(tab.icon_label.isHidden() and tab.count.isVisible() for tab in panel.tabs.values())
    assert panel.summary.isVisible()
    panel.bar.layout().activate()
    assert panel.summary.width() >= panel.summary.sizeHint().width()
    for width in range(panel.width(), 240, -10):
        panel.resize(width, 40)
        if all(tab.count.isHidden() for tab in panel.tabs.values()):
            break
    assert all(tab.count.isHidden() for tab in panel.tabs.values())
    assert panel.summary.isVisible()
    panel.resize(240, 40)
    assert panel.summary.isHidden()
    panel.resize(700, 40)
    assert panel.summary.isVisible() and all(tab.icon_label.isVisible() for tab in panel.tabs.values())
