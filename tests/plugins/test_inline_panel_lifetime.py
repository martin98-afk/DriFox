"""会话和窗口销毁后，插件面板不得留下失效的迁卡记录。"""

import gc
import weakref
from types import SimpleNamespace

from tests.plugins.test_card_inline_panel_slot import _FakePanel, _StubCard


def test_dead_cards_release_only_their_own_panel_entry(fresh_registry):
    reg = fresh_registry
    reg.register_card_inline_panel("demo", "panel", _FakePanel)
    host = SimpleNamespace(_window_id="win")
    card = None
    for i in range(500):
        card = _StubCard(str(i))
        assert reg.attach_card_inline_panel("panel", host, card=card, session_id=str(i))
    assert card is not None
    previous = weakref.ref(card)
    current = _StubCard("next")
    assert reg.attach_card_inline_panel("panel", host, card=current, session_id="499")
    assert card.removed == ["panel"]
    del card
    gc.collect()
    assert previous() is None
    assert len(reg._inline_panel_cards["panel"]) == 1
    assert reg.attach_card_inline_panel("panel", host, card=current, session_id="499")
    reg.detach_card_inline_panel("panel")
    assert current.removed == ["panel"]


def test_disposal_after_reload_keeps_new_binding(fresh_registry):
    reg = fresh_registry
    host = SimpleNamespace(_window_id="win")
    first = _StubCard("first")
    reg.register_card_inline_panel("demo", "panel", _FakePanel)
    reg.attach_card_inline_panel("panel", host, card=first, session_id="s")
    reg._loaded_plugins.add("demo")
    reg.unload_plugin("demo")
    second = _StubCard("second")
    reg.register_card_inline_panel("demo", "panel", _FakePanel)
    reg.attach_card_inline_panel("panel", host, card=second, session_id="s")
    del first
    gc.collect()
    reg.detach_card_inline_panel("panel")
    assert second.removed == ["panel"]


def test_close_window_releases_non_weak_cards_and_isolates_identifiers(fresh_registry):
    class FixedCard:
        __slots__ = ("removed",)

        def __init__(self):
            self.removed = []

        def ensure_inline_panel(self, name):
            return name

        def remove_inline_panel(self, name):
            self.removed.append(name)

    reg = fresh_registry
    reg.register_card_inline_panel("demo", "panel", _FakePanel)
    cards = [FixedCard() for _ in range(3)]
    for card, (wid, sid) in zip(cards, [("a:b", "c"), ("a", "b:c"), ("other", "c")], strict=True):
        host = SimpleNamespace(_window_id=wid)
        assert reg.attach_card_inline_panel("panel", host, card=card, session_id=sid)
    assert all(not card.removed for card in cards)
    reg.unregister_window("a:b")
    assert len(reg._inline_panel_cards["panel"]) == 2
    reg.detach_card_inline_panel("panel")
    assert cards[1].removed == cards[2].removed == ["panel"]
