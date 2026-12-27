"""独立测量 UI 变更通知到旧消息卡片刷新。替换网页提交端，保留实际 Markdown 转换。"""

from statistics import median, quantiles
from time import perf_counter
from types import SimpleNamespace
from weakref import ref

import pytest
from PyQt5.QtCore import QEventLoop, QTimer, Qt
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend import window_registry
from plugins.qt_frontend.main_widget import OpenAIChatToolWindow
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.message_card import MessageCard


@pytest.mark.perf
def test_custom_refresh_heartbeat(qapp, monkeypatch, qtbot):
    registry = UIPluginRegistry()
    monkeypatch.setattr(UIPluginRegistry, "_instance", registry)
    window = QWidget()
    qtbot.addWidget(window)
    window._is_destroyed = False
    monkeypatch.setattr(window_registry, "window_instances", [ref(window)])
    monkeypatch.setattr(window_registry, "last_hot_reload_fingerprint", None)
    monkeypatch.setattr(OpenAIChatToolWindow, "_last_hot_reload_at", 0)
    caller = SimpleNamespace(backend=True, _show_reload_status=lambda name: None)
    cards, ticks, dispatch, gaps, delivery = [], [], [], [], []
    loop, pulse, timeout = QEventLoop(), QTimer(), QTimer()
    pulse.setTimerType(Qt.PreciseTimer)
    pulse.timeout.connect(lambda: ticks.append(perf_counter()))
    timeout.setSingleShot(True)
    timeout.timeout.connect(loop.quit)

    def commit(immediate):
        nonlocal count
        count += 1
        if count == len(cards):
            QTimer.singleShot(0, loop.quit)

    for _ in range(80):
        card = MessageCard("assistant", parent=window, animate_entry=False, show_footer=False)
        card._content_data = [{"type": "custom", "custom_type": "demo", "data": {}}]
        card._lazy_rendered = True
        card.viewer = SimpleNamespace(_markdown_text="", _schedule_render=commit)
        cards.append(card)

    def render(data, context):
        # 每张卡固定约 0.25 ms 的同步渲染工作。
        end = perf_counter() + 0.00025
        while perf_counter() < end:
            pass
        return f"version-{version}"

    registry.register_content_renderer("demo", "demo", render)
    pulse.start(2)
    try:
        for version in range(11):
            count = 0
            timeout.start(3000)
            start = perf_counter()
            ticks[:] = [start]
            OpenAIChatToolWindow._on_plugin_hot_reload(
                caller, {"ui": True, "_event_seq": version, "_plugin_name": "demo"}
            )
            dispatch.append(1000 * (perf_counter() - start))
            loop.exec_()
            ticks.append(perf_counter())
            assert timeout.isActive() and count == len(cards)
            timeout.stop()
            assert all(f"version-{version}" in card.viewer._markdown_text for card in cards)
            gaps.append(1000 * max(b - a for a, b in zip(ticks, ticks[1:])))
            delivery.append(1000 * (ticks[-1] - start))
        for label, series in (("dispatch", dispatch), ("delivery", delivery), ("gap", gaps)):
            p95 = quantiles(series[1:], n=100, method="inclusive")[94]
            print(f"custom-{label} p50={median(series[1:]):.3f} p95={p95:.3f} max={max(series):.3f}")
    finally:
        pulse.stop()
        timeout.stop()
        for card in cards:
            card.viewer = None
