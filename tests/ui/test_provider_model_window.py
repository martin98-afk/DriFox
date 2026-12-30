"""在设置内嵌表单实测大模型清单、键盘与跨屏批量修改。"""

import pytest
from PyQt5.QtCore import Qt


@pytest.mark.ui
def test_provider_window_in_settings(ui_app, qtbot, ui_capture):
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard
    from plugins.qt_frontend.widgets.cards.settings.provider_edit_web_card import ProviderEditWebCard

    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.resize(1120, 680)
    card.show()
    card._set_active_page("provider")
    page = card.providerWebSection
    qtbot.waitUntil(lambda: page._committed_height > 0 and not page._waiting_for_content, timeout=10000)
    names = [f"example-{i:04d}" for i in range(1200)]
    form = ProviderEditWebCard(
        provider_name="示例服务商",
        provider_info={"模型列表": names},
        is_new=False,
        embedded_page=page,
        parent=card,
    )
    card.open_provider_form(form)
    view = page._view

    def js(code):
        response = []
        view.runJavaScript(code, response.append)
        qtbot.waitUntil(lambda: bool(response))
        return response[0]

    qtbot.waitUntil(lambda: page._inner_scroll and js("!!document.querySelector('.models-list.windowed')"))
    js("""
        window.table = document.querySelector('.models-list');
        window.shownRows = () => [...table.querySelectorAll('.model-row')];
        window.check = table.querySelector('.model-head-check');
        window.toolbar = document.querySelector('.models-toolbar');
        window.jump = () => window.scrollTo(0, document.body.scrollHeight);
        window.inView = line => line.getBoundingClientRect().top >= 0 &&
            line.getBoundingClientRect().bottom <= innerHeight + 1;
        window.clearOfToolbar = line =>
            inView(line) && line.getBoundingClientRect().top >= toolbar.getBoundingClientRect().bottom - 1;
        window.middle = () => window.scrollTo(0,table.offsetHeight/2);
        window.filled = () => shownRows().some(line => {
            const rect = line.getBoundingClientRect();
            return rect.top <= innerHeight/2 && rect.bottom >= innerHeight/2;
        });
        document.querySelector('.models input').focus();
    """)
    assert js("shownRows().length") < 60
    qtbot.keyClick(view, Qt.Key.Key_Down)
    qtbot.waitUntil(lambda: js("document.activeElement === shownRows()[0].firstElementChild"))
    ui_capture(card, "models-focus")
    qtbot.keyClick(view, Qt.Key.Key_PageDown)
    qtbot.waitUntil(lambda: js("shownRows().indexOf(document.activeElement.parentNode) > 1"))
    qtbot.keyClick(view, Qt.Key.Key_PageUp)
    qtbot.waitUntil(lambda: js("document.activeElement.parentNode.dataset.model") == form._models[0])
    qtbot.keyClick(view, Qt.Key.Key_End)
    qtbot.waitUntil(lambda: js("document.activeElement.parentNode.dataset.model") == form._models[-1])
    qtbot.waitUntil(lambda: js("inView(shownRows().at(-1))"))
    qtbot.keyClick(view, Qt.Key.Key_Space)
    qtbot.keyClick(view, Qt.Key.Key_Home)
    qtbot.waitUntil(lambda: js("document.activeElement.parentNode.dataset.model") == form._models[0])
    qtbot.waitUntil(lambda: js("clearOfToolbar(shownRows()[0])"))
    qtbot.keyClick(view, Qt.Key.Key_Space, modifier=Qt.KeyboardModifier.ShiftModifier)
    qtbot.waitUntil(lambda: js("check.getAttribute('aria-checked')") == "true")
    ui_capture(card, "models-selection", delay=180)
    js("document.querySelector('.models-batch-bar button:nth-child(3)').click()")
    qtbot.waitUntil(lambda: len(form._disabled) == len(names))
    qtbot.waitUntil(lambda: js("shownRows()[0].dataset.enabled") == "false")
    for width in (1120, 640, 920):
        card.resize(width, 630)
        qtbot.waitUntil(lambda: js("innerWidth < 480") == (width == 640))
        js("middle()")
        qtbot.waitUntil(lambda: js("filled()"))
        ui_capture(card, f"models-mid-{width}", delay=120)
        assert js("document.body.scrollWidth <= innerWidth && shownRows().length < 60")
        assert js("inView(toolbar)")
        js("jump()")
        qtbot.waitUntil(lambda: js("shownRows().at(-1).dataset.model") == form._models[-1])
        qtbot.waitUntil(lambda: js("inView(shownRows().at(-1))"))
        assert js("shownRows().at(-1).querySelector('.switch').getAttribute('aria-checked')") == "false"
        ui_capture(card, f"models-tail-{width}")
    js("document.querySelector('.models-top').click()")
    qtbot.waitUntil(lambda: js("scrollY < 1 && inView(document.querySelector('.pr-form-save'))"))
    js("middle()")
    qtbot.waitUntil(lambda: js("filled()"))
    js("""
        window.query = document.querySelector('.models-toolbar input');
        query.value = 'example-0';
        query.dispatchEvent(new Event('input'));
    """)
    qtbot.waitUntil(lambda: js("shownRows()[0].dataset.model === 'example-0000' && clearOfToolbar(shownRows()[0])"))
    card.show_provider_list()
    qtbot.waitUntil(lambda: not page._inner_scroll)
