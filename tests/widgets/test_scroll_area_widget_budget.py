"""原生滚动区避免每个列表重复创建 qfluent 平滑滚动条子树。"""

from PyQt5.QtWidgets import QScrollArea, QWidget


def test_native_scroll_area_has_smaller_widget_tree(qapp):
    from qfluentwidgets import ScrollArea

    native = QScrollArea()
    native.setWidget(QWidget())
    fluent = ScrollArea()
    fluent.setWidget(QWidget())

    assert len(native.findChildren(QWidget)) == 6
    assert len(fluent.findChildren(QWidget)) >= 16


def test_settings_pages_use_native_scroll_areas(qapp):
    from app.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = LLMSettingsCard()
    assert type(card._nav_scroll) is QScrollArea
    assert type(card._page_widgets["personal"]) is QScrollArea

    page = card._ensure_page_container("common")
    assert type(page) is QScrollArea
    assert page.widget() is not None
