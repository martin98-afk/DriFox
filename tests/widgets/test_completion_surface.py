"""补全卡主题更新应保留滚动内容，避免改变容器和子控件的样式。"""

import pytest
from PyQt5.QtCore import QEvent, QObject
from PyQt5.QtGui import QColor

from plugins.qt_frontend.utils import design_tokens
from plugins.qt_frontend.widgets.cards.floating.command_card import CommandCard
from plugins.qt_frontend.widgets.cards.floating.file_mention_card import FileMentionCard


@pytest.mark.parametrize("card_type", [CommandCard, FileMentionCard])
def test_completion_surface_and_scrollbar_update_locally(qtbot, monkeypatch, card_type):
    card = card_type()
    qtbot.addWidget(card)
    card.resize(580, 280)
    card.show()
    area = card._scroll_area
    # 单独露出面板，检查阴影内侧的实际底色。
    area.hide()
    card.setFixedHeight(180)
    changes = []

    class Watch(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.Type.StyleChange:
                changes.append(obj)
            return False

    watch = Watch(card)
    for widget in (card, area, area.viewport(), card._scroll_content):
        widget.installEventFilter(watch)
    theme = design_tokens.current_theme().copy()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(design_tokens, "current_theme", lambda: theme)
            for bg, handle in (("#172436", "#7190ac"), ("#fffaf3", "#34567a")):
                theme.update(card_bg=bg, scrollbar_handle_bg=handle)
                card.refresh_style()
                image = card.grab().toImage()
                assert image.pixelColor(image.width() // 2, image.height() // 2) == QColor(bg)
                assert handle in area.verticalScrollBar().styleSheet()
                assert not changes
    finally:
        design_tokens.Colors.refresh()
        card.dismiss()
