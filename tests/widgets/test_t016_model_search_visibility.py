"""使用本地 Servo 验证选模页面的滚动、搜索和真实桥接。"""

import pytest

from app.widgets.cards.settings import model_selector_card as picker
from app.widgets.servo_view import servo_host_path


def test_snapshot(qtbot, monkeypatch):
    monkeypatch.setattr(picker, "_provider_icon_uri", lambda name: "")
    monkeypatch.setattr(picker, "resolve_capabilities_for_model", lambda model, provider: {"note": provider})
    card = picker.ModelSelectorCardContent()
    qtbot.addWidget(card)
    rows = [("A", ["m", " M ", "n"], False), ("B", ["m"], True)]
    for _ in range(2):
        card.set_providers_data(rows, "B", "m", {"B": "actual"})
    assert card._revision == 1
    assert card._choices == [("A", "m"), ("A", "n"), ("B", "m")]
    assert card._groups[1]["models"][0]["selected"]
    assert "actual" in card._groups[1]["models"][0]["tip"]
    card.set_providers_data(rows, "A", "n")
    assert card._revision == 2
    assert card._groups[0]["models"][1]["selected"]


@pytest.fixture
def page(qtbot, monkeypatch):
    if servo_host_path() is None:
        pytest.skip("需要本地 Servo 宿主")
    monkeypatch.setattr(picker, "_provider_icon_uri", lambda name: "")
    monkeypatch.setattr(picker, "resolve_capabilities_for_model", lambda *args: {})
    card = picker.ModelSelectorCardContent()
    qtbot.addWidget(card)
    card.resize(940, 460)
    rows = [(p, [f"model-{i}" for i in range(40)], p == "B") for p in ["A", "B"]]
    card.set_providers_data(rows, "B", "model-13")
    card.show()
    qtbot.waitUntil(lambda: card._ready, timeout=15000)

    def js(script):
        result = []
        card._view.runJavaScript(script, result.append)
        qtbot.waitUntil(lambda: bool(result), timeout=4000)
        return result[0]

    return card, js


def test_search_and_choose(page, qtbot):
    card, js = page
    assert js("document.activeElement.id") == "search"
    assert js("visible.length") == 80
    js("window.firstRow = visible[0]; input.value='MODEL-13';input.oninput()")
    assert js("visible.length") == 2
    js("input.value='xyz';input.oninput()")
    assert js("!byId('empty').hidden && groups.every(g=>g.section.hidden)")
    js("input.value='b';input.oninput()")
    assert js("visible.length") == 40
    js("byId('clear').click()")
    assert js("visible[0] === window.firstRow")
    with qtbot.waitSignal(card.modelSelected, timeout=3000) as chosen:
        js("input.value='model-13';input.oninput();for (const key of ['ArrowDown','Enter']) input.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true}))")
    assert chosen.args == ["B", "model-13"]
    for key, signal in [("edit", card.editRequested), ("add", card.addRequested), ("close", card.closeRequested)]:
        with qtbot.waitSignal(signal, timeout=3000):
            js(f"byId('{key}').click()")


def test_half_header_and_reopen(page, qtbot):
    card, js = page
    first = js("list.scrollTop")
    assert first > 0
    assert js("stuck.name") == "b"
    bottom = js("input.getBoundingClientRect().top")
    js("list.scrollTop=0;syncHeader()")
    assert js("pinned.hidden")
    js("list.scrollTop=groups[0].head.offsetHeight*.4;syncHeader()")
    assert js("pinned.hidden")
    js("list.scrollTop=groups[0].head.offsetHeight*.7;syncHeader()")
    assert js("stuck.name") == "a"
    assert js("getComputedStyle(groups[0].head).visibility") == "hidden"
    assert js("input.getBoundingClientRect().top") == bottom
    js("pinned.click()")
    assert js("visible.length") == 40
    card.hide()
    card.show()
    qtbot.waitUntil(lambda: js("list.scrollTop") == first, timeout=3000)
    assert js("stuck.name") == "b"



@pytest.mark.parametrize(('width', 'size'), [(940, 23), (640, 16)])
def test_desktop_picker_keeps_columns(page, qtbot, width, size):
    card, js = page
    card.resize(width, 460)
    qtbot.waitUntil(lambda: js('document.body.clientWidth') == width)
    js(f"document.body.style.fontSize='{size}px'; layout()")
    assert js("document.querySelector('header .price').offsetWidth > 0")
    assert js("byId('edit').innerText.includes('供应商')")
    assert js("document.querySelector('label svg') !== null")
    assert js("document.querySelector('.model').scrollWidth <= list.clientWidth")
    assert js("Math.abs(document.querySelector('.model .price').getBoundingClientRect().right - "
              "document.querySelector('header .price').getBoundingClientRect().right) < 2")
    assert js("Math.abs(document.querySelector('.name').getBoundingClientRect().top - "
              "document.querySelector('.model .price').getBoundingClientRect().top) < 5")
