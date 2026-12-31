"""统计页脚切换卡片和卸载时主动退订，迟到的后台结果不能刷新旧卡片。"""

from importlib import import_module
from threading import Event

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent, QObject

insights = import_module("plugins.runtime-insights.ui")


@pytest.mark.parametrize("event", ["switch", "settle", "close", "destroy"])
def test_card_retires_unfinished_subscription(qtbot, event):
    listeners = {}
    refresh = []

    def subscribe(sid, tid, callback):
        listeners[tid] = callback
        return lambda: listeners.pop(tid)

    plugin = insights.Insights({"runtime.turn.subscribe": subscribe, "runtime.turn.metrics": lambda *_: None})
    card = QObject()
    ctx = dict(
        card=card,
        role="assistant",
        streaming=True,
        session_id="s",
        turn_id="first",
        refresh_stats=lambda: refresh.append("tick"),
        live_text="abcd",
        live_gen_s=1,
    )
    plugin.footer(ctx)
    qtbot.waitUntil(lambda: "first" in listeners)
    old = listeners["first"]
    if event == "switch":
        ctx.update(turn_id="second")
        plugin.footer(ctx)
        qtbot.waitUntil(lambda: "second" in listeners)
    elif event == "settle":
        ctx.update(streaming=False, elapsed=4)
        assert plugin.sample(ctx)["series"] == ((1, 1),)
    elif event == "close":
        plugin.close()
    else:
        card.deleteLater()
    qtbot.waitUntil(lambda: "first" not in listeners, timeout=1000)
    old(dict(revision=1, status="running", context={}))
    assert not refresh
    if event == "switch":
        listeners["second"](dict(revision=2, status="running", context={}))
        assert refresh == ["tick"]
    plugin.close()
    qtbot.waitUntil(lambda: not listeners)
    if event != "destroy":
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert not card.receivers(card.destroyed)


def test_late_subscribe_is_retired_without_reading_or_blocking_ui(qtbot):
    started, release, stopped = Event(), Event(), Event()
    reads = []

    def subscribe(*_):
        started.set()
        release.wait(3)
        return stopped.set

    plugin = insights.Insights(
        {"runtime.turn.subscribe": subscribe, "runtime.turn.metrics": lambda *_: reads.append(1)}
    )
    ctx = dict(card=QObject(), role="assistant", streaming=True, session_id="s", turn_id="one")
    try:
        plugin.footer(ctx)
        qtbot.waitUntil(started.is_set)
        plugin.close()
    finally:
        release.set()
    qtbot.waitUntil(stopped.is_set, timeout=1000)
    assert not reads


@pytest.mark.parametrize("event", ["switch", "destroy"])
def test_replaced_tool_read_cannot_refresh_another_turn(qtbot, event):
    started, release = Event(), Event()
    refresh = []

    def read(*_):
        started.set()
        release.wait(3)
        return dict(status="running", revision=1, context={})

    plugin = insights.Insights({"runtime.turn.metrics": read})
    card = QObject()
    ctx = dict(
        card=card,
        role="assistant",
        streaming=True,
        session_id="s",
        turn_id="one",
        completed_tools=1,
        refresh_stats=lambda: refresh.append("stale"),
    )
    try:
        plugin.footer(ctx)
        qtbot.waitUntil(started.is_set)
        if event == "switch":
            ctx.update(turn_id="two", completed_tools=0)
            plugin.footer(ctx)
        else:
            card.deleteLater()
            qtbot.waitUntil(lambda: sip.isdeleted(card))
        with qtbot.waitSignal(plugin.tool_ready):
            release.set()
        assert refresh == []
    finally:
        release.set()
        plugin.close()


def test_stale_terminal_read_cannot_cancel_newer_subscription(qtbot):
    started, release, stopped = Event(), Event(), Event()
    callbacks = []

    def subscribe(sid, tid, callback):
        callbacks.append(callback)
        return stopped.set

    def read(*_):
        started.set()
        release.wait(3)
        return dict(status="completed", revision=1, context={})

    plugin = insights.Insights({"runtime.turn.subscribe": subscribe, "runtime.turn.metrics": read})
    ctx = dict(card=QObject(), role="assistant", streaming=True, session_id="s", turn_id="one")
    try:
        plugin.footer(ctx)
        qtbot.waitUntil(started.is_set)
        callbacks[0](dict(status="running", revision=2, context={}))
        with qtbot.waitSignal(plugin.changed):
            release.set()
        sample = plugin.samples[ctx["card"]]
        assert sample.record["revision"] == 2
        assert not stopped.wait(0.05)
    finally:
        release.set()
        plugin.close()
    qtbot.waitUntil(stopped.is_set)


def test_late_tool_read_does_not_replace_newer_hover_metrics(qtbot):
    started, release = Event(), Event()

    def read(*_):
        started.set()
        release.wait(3)
        return dict(status="running", revision=1, context={"last_request_tokens": 1})

    plugin = insights.Insights({"runtime.turn.metrics": read})
    ctx = dict(card=QObject(), role="assistant", streaming=True, session_id="s", turn_id="one", completed_tools=1)
    try:
        plugin.footer(ctx)
        qtbot.waitUntil(started.is_set)
        sample = plugin.samples[ctx["card"]]
        sample.record = dict(status="running", revision=3, context={"last_request_tokens": 42})
        with qtbot.waitSignal(plugin.tool_ready):
            release.set()
        assert sample.record == dict(status="running", revision=3, context={"last_request_tokens": 42})
    finally:
        release.set()
        plugin.close()
