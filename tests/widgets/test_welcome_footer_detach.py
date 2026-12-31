"""欢迎卡片清理和页脚归还页签的先后次序均不应影响销毁。"""

from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.message_card import create_welcome_card
from plugins.qt_frontend.widgets.welcome_footer import WelcomeFooter


def test_footer_returns_tabs_even_when_card_has_disconnected_its_signals(qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    footer = WelcomeFooter(host, QWidget(host))
    card = create_welcome_card(parent=host)
    tabs = card._welcome_tab_host
    assert tabs is not None

    notifications = []
    card.welcomeLayoutChanged.connect(lambda: notifications.append(True))
    footer.attach(card)
    footer.detach()
    card.welcomeLayoutChanged.emit()
    assert notifications == [True] and tabs.parentWidget() is card

    footer.attach(card)
    assert tabs.parentWidget() is footer
    card.cleanup()
    footer.detach(keep_space=True)
    assert tabs.parentWidget() is card and not footer.showing_home
    footer.detach()
    assert footer.isHidden()
