"""更新选中模型不打断搜索、键盘定位或折叠状态。"""

import pytest

from plugins.qt_frontend.widgets.cards.settings import model_selector_card as picker
from plugins.qt_frontend.widgets.servo_view import servo_host_path


@pytest.fixture
def catalog(monkeypatch, qtbot):
    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    prices = {}
    monkeypatch.setattr(
        "plugins.conversation_engine.core.modelmeta.model_capabilities.resolve_capabilities_for_model",
        lambda name, provider: {"cost": prices},
    )
    monkeypatch.setattr(picker, "_provider_icon_uri", lambda name: "")
    card = picker.ModelSelectorCardContent()
    qtbot.addWidget(card)
    card.resize(580, 450)

    def js(script):
        results = []
        card._view.runJavaScript(script, results.append)
        qtbot.waitUntil(lambda: bool(results), timeout=5000)
        return results[0]

    yield card, prices, js
    card.hide()
    card._release()


@pytest.mark.parametrize("size", [24, 500])
def test_selection_only_keeps_view_and_keyboard_target(catalog, qtbot, size):
    card, _, js = catalog
    data = [("示例", [f"model-{i}" for i in range(size)], True), ("其他", ["other-model"], False)]
    card.set_providers_data(data, "示例", "model-0")
    card.show()
    qtbot.waitUntil(lambda: card._web_height > 0, timeout=10000)
    js("""input.value='model'; input.oninput(); groups[1].head.click();
          point(visible[21]); window.anchor = byId('row-21'); window.oldY = list.scrollTop""")
    assert js("!!window.anchor && window.oldY>0 && groups[1].body.hidden")
    old_revision = card._revision
    card.set_providers_data(data, "示例", "model-20")
    assert card._revision > old_revision
    assert js("byId('row-21') === window.anchor && groups[1].body.hidden && list.scrollTop===window.oldY")
    assert js("input.value==='model' && document.activeElement===input && window.anchor.classList.contains('pointed')")
    assert js("byId('row-20').getAttribute('aria-selected')==='true' && !!byId('row-20').querySelector('.tick svg')")
    with qtbot.waitSignal(card.modelSelected, timeout=3000) as signal:
        js("input.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))")
    assert signal.args == ["示例", "model-21"]
    card.set_providers_data(data, "示例", "missing")
    assert js("!list.querySelector('[aria-selected=true]') && !list.querySelector('.tick svg')")


def test_hidden_metadata_change_survives_later_selection(catalog, qtbot):
    card, prices, js = catalog
    data = [("示例", ["one", "two"], True)]
    card.set_providers_data(data, "示例", "one")
    card.show()
    qtbot.waitUntil(lambda: card._web_height > 0, timeout=10000)
    js("window.oldRow = byId('row-1')")
    card.hide()
    prices["input"] = 2.5
    card.set_providers_data(data, "示例", "one")
    card.set_providers_data(data, "示例", "two")
    card.show()
    qtbot.waitUntil(lambda: card._web_height > 0, timeout=10000)
    assert js("byId('row-1')!==window.oldRow && byId('row-1').querySelector('.price').textContent==='2.5'")
    assert js("byId('row-1').getAttribute('aria-selected')==='true'")
    received = []
    card.modelSelected.connect(lambda *args: received.append(args))
    js("window.oldRow.click(); byId('row-0').click()")
    qtbot.waitUntil(lambda: bool(received))
    assert received == [("示例", "one")]
