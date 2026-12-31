"""通过实际 Servo 点击筛选接入方式，并检查窄窗口和空结果恢复。"""

import pytest
from PyQt5.QtCore import QPoint, Qt


@pytest.mark.ui
def test_provider_template_filter(ui_app, qtbot, ui_capture, monkeypatch):
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    def templates():
        return [
            {"key": key, "label": key, "items": [{"name": name}]}
            for key, name in (("OAuth", "Alpha"), ("API", "Beta"), ("Coding Plan", "Gamma"))
        ]

    card = LLMSettingsCard()
    qtbot.addWidget(card)
    monkeypatch.setattr(card, "_provider_wall_groups", templates)
    card.resize(900, 630)
    card.show()
    card._set_active_page("provider")
    card.show_provider_wall()
    section = card.providerWebSection
    qtbot.waitUntil(lambda: section._committed_height > 0 and not section._waiting_for_content, timeout=10000)
    view = section._view

    def read(js):
        result = []
        view.runJavaScript(js, result.append)
        qtbot.waitUntil(lambda: bool(result))
        return result[0]

    def click(selector):
        x, y = read(
            f"""(() => {{
                const r = document.querySelector('{selector}').getBoundingClientRect();
                return [r.x + r.width / 2, r.y + r.height / 2];
            }})()"""
        )
        qtbot.mouseClick(view, Qt.LeftButton, pos=QPoint(round(x), round(y)))

    def names():
        return read("Array.from(document.querySelectorAll('.pr-wall-tile'), b => b.dataset.name)")

    qtbot.waitUntil(lambda: names() == ["Alpha", "Beta", "Gamma"])
    click('.pr-methods button[data-method="API"]')
    qtbot.waitUntil(lambda: names() == ["Beta"])
    ui_capture(card, "api-method")
    click(".pr-search input")
    qtbot.keyClicks(view, "alpha")
    qtbot.waitUntil(lambda: names() == [])
    click(".pr-view-wall .pr-empty button")
    qtbot.waitUntil(lambda: names() == ["Alpha"])
    assert read("document.querySelector('.pr-search input').value") == "alpha"
    qtbot.keyClick(view, Qt.Key_Escape)
    qtbot.waitUntil(lambda: len(names()) == 3)
    qtbot.keyClicks(view, "beta api key")
    qtbot.waitUntil(lambda: names() == ["Beta"])
    card.resize(640, 590)
    qtbot.waitUntil(lambda: read("innerWidth") < 450)
    assert read("document.documentElement.scrollWidth <= innerWidth")
    card.show_provider_list()
    qtbot.waitUntil(lambda: read("document.querySelector('.pr-methods').hidden"))
    assert not read("document.querySelector('.pr-catalog').hidden")
    query = "document.querySelector('.pr-search input').value"
    assert read(query) == ""
    assert read("document.querySelector('.pr-search .field-hint').textContent") == "搜索供应商 / 模型"
    assert not read("document.querySelector('.pr-search input').hasAttribute('placeholder')")
    click(".pr-search input")
    qtbot.keyClicks(view, "saved")
    qtbot.waitUntil(lambda: read(query) == "saved")
    card.show_provider_wall()
    qtbot.waitUntil(lambda: read(query) == "beta api key")
    assert names() == ["Beta"]
    assert read("document.querySelector('.pr-search .field-hint').textContent") == "搜索供应商模板"
    assert read("document.querySelector('.pr-search .field-hint').style.display") == "none"
    card.show_provider_list()
    qtbot.waitUntil(lambda: read(query) == "saved")
