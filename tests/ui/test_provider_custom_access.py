"""用实际 Servo 输入检查供应商模板搜索和自定义接入。"""

import pytest
from PyQt5.QtCore import QPoint, Qt


@pytest.mark.ui
def test_custom_access_and_immediate_enter(ui_app, qtbot, monkeypatch):
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = LLMSettingsCard()
    qtbot.addWidget(card)
    items = [{"name": "Demo One"}, {"name": "Demo Two", "raw_name": "demo-2"}]
    monkeypatch.setattr(card, "_provider_wall_groups", lambda: [{"key": "API", "label": "API", "items": items}])
    card.resize(700, 590)
    card.show()
    card._set_active_page("provider")
    card.show_provider_wall()
    section = card.providerWebSection
    qtbot.waitUntil(lambda: section._committed_height > 0 and not section._waiting_for_content, timeout=10000)
    view = section._view
    picks = []
    card.llmProviderCard.presetPicked.connect(picks.append)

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

    count = "document.querySelectorAll('.pr-wall-tile').length"
    qtbot.waitUntil(lambda: read(count) == 2)
    click(".pr-search input")
    qtbot.keyClicks(view, "demo")
    qtbot.keyClick(view, Qt.Key_Return)
    qtbot.waitUntil(lambda: read("document.activeElement.dataset.name || ''") == "Demo One")
    assert not picks
    click(".pr-search input")
    qtbot.keyClick(view, Qt.Key_Escape)
    qtbot.keyClicks(view, "two")
    qtbot.keyClick(view, Qt.Key_Return)
    qtbot.waitUntil(lambda: picks == ["demo-2"])
    qtbot.keyClicks(view, "xyz")
    qtbot.waitUntil(lambda: read(count) == 0)
    click(".pr-custom")
    qtbot.waitUntil(lambda: picks == ["demo-2", "__custom__"])
    card.show_provider_list()
    qtbot.waitUntil(lambda: read("document.querySelector('.pr-custom').hidden"))
