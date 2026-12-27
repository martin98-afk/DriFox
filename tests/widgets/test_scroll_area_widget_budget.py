"""原生滚动区避免每个列表重复创建 悬浮滚动条子树。"""

from PyQt5.QtWidgets import QScrollArea, QWidget


def test_scroll_area_has_native_widget_budget(qapp):
    from plugins.qt_frontend.qt import ScrollArea

    native = QScrollArea()
    native.setWidget(QWidget())
    styled = ScrollArea()
    styled.setWidget(QWidget())

    assert len(native.findChildren(QWidget)) == 6
    assert len(styled.findChildren(QWidget)) == len(native.findChildren(QWidget))


def test_settings_pages_use_native_scroll_areas(qapp):
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = LLMSettingsCard()
    assert type(card._nav_scroll) is QScrollArea
    assert type(card._page_widgets["personal"]) is QScrollArea

    page = card._ensure_page_container("common")
    assert type(page) is QScrollArea
    assert page.widget() is not None
