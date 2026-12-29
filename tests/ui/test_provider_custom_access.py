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


@pytest.mark.ui
def test_saved_provider_searches_all_models(ui_app, qtbot, monkeypatch, ui_capture):
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard, _ProviderListBridge

    providers = {
        "demo": {
            "provider_name": "Demo",
            "模型名称": "alpha",
            "模型列表": ["alpha", "beta-chat", "gamma-pro"],
            "模型关闭列表": ["gamma-pro"],
        },
        "other": {"provider_name": "Other", "模型名称": "classic"},
    }
    monkeypatch.setattr(_ProviderListBridge, "_providers", lambda self: providers)
    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.resize(800, 590)
    card.show()
    card._set_active_page("provider")
    card.show_provider_list()
    section = card.providerWebSection
    qtbot.waitUntil(lambda: section._committed_height > 0 and not section._waiting_for_content, timeout=10000)
    view = section._view

    def read(js):
        result = []
        view.runJavaScript(js, result.append)
        qtbot.waitUntil(lambda: bool(result))
        return result[0]

    rows = "Array.from(document.querySelectorAll('.provider-row'), r => r.dataset.provider)"
    qtbot.waitUntil(lambda: len(read(rows)) == 2)
    read("document.querySelector('.pr-search input').focus()")
    qtbot.keyClicks(view, "BETA")
    qtbot.waitUntil(lambda: read("document.querySelector('.pr-summary').textContent.includes('匹配')"))
    ui_capture(card, "provider-search-model")
    assert read(rows) == ["demo"]
    heading = "document.querySelector('.provider-group .plugin-name').textContent"
    assert read(heading).endswith("（1）")
    desc = "document.querySelector('.provider-desc')?.textContent || ''"
    assert "beta-chat" in read(desc)
    qtbot.keyClick(view, Qt.Key_Escape)
    qtbot.keyClicks(view, "demo gamma")
    qtbot.waitUntil(lambda: "gamma-pro" in read(desc))
    assert "未启用" in read(desc)
    ui_capture(card, "provider-search-disabled")
    qtbot.keyClick(view, Qt.Key_Escape)
    qtbot.keyClicks(view, "beta gamma")
    qtbot.waitUntil(lambda: read(rows) == [])
    qtbot.keyClick(view, Qt.Key_Escape)
    qtbot.keyClicks(view, "classic")
    qtbot.waitUntil(lambda: read(rows) == ["other"])
    qtbot.keyClick(view, Qt.Key_Escape)
    qtbot.waitUntil(lambda: len(read(rows)) == 2)
    assert read(desc) == "3 个模型 · 2 启用"
    assert read(heading).endswith("（2）")
