"""反复会话切换后，测量内嵌插件面板记录的存活规模和卸载成本。"""

import gc
import tracemalloc
from time import perf_counter
from types import SimpleNamespace

import pytest

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from tests.plugins.test_card_inline_panel_slot import _FakePanel, _StubCard


@pytest.mark.perf
def test_inline_panel_turnover(qapp):
    registry = UIPluginRegistry()
    registry.register_card_inline_panel("demo", "panel", _FakePanel)
    host = SimpleNamespace(_window_id="long-run")
    live = []
    owns_trace = not tracemalloc.is_tracing()
    if owns_trace:
        tracemalloc.start()
    try:
        gc.collect()
        before = tracemalloc.get_traced_memory()[0]
        card = None
        for i in range(10_000):
            card = _StubCard(str(i))
            registry.attach_card_inline_panel("panel", main_widget=host, card=card, session_id=f"s{i}")
            if i % 500 == 0:
                live.append(card)
        del card
        gc.collect()
        retained = tracemalloc.get_traced_memory()[0] - before
        entries = len(registry._inline_panel_cards.get("panel", {}))
        started = perf_counter()
        registry.detach_card_inline_panel("panel")
        elapsed = (perf_counter() - started) * 1000
        assert all(card.removed == ["panel"] for card in live)
        print(f"inline panel entries={entries} live={len(live)} retained={retained} bytes detach={elapsed:.3f} ms")
    finally:
        if owns_trace:
            tracemalloc.stop()
        registry.reset()
