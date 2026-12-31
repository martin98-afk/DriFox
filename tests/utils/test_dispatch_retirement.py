"""主线程排队与取消的生命周期，使用独立队列避免触及桌面适配器。"""

import weakref
from types import SimpleNamespace

import pytest

from plugins.foundation.infra import dispatch


@pytest.mark.parametrize("by_handle", [False, True])
def test_queued_disconnect_releases_callback_capture_immediately(monkeypatch, by_handle):
    class Window:
        pass

    pending = []
    monkeypatch.setattr(dispatch, "post", pending.append)
    channel = dispatch.Channel()
    seen = []
    window = Window()
    ref = weakref.ref(window)

    def callback(owner=window):
        seen.append(owner)

    token = channel.connect(callback, mode="queued")
    channel.emit()
    channel.disconnect(token if by_handle else callback)
    del callback, window
    assert len(pending) == 1
    assert ref() is None
    pending.pop()()
    assert seen == []


def test_reentrant_disconnect_avoids_posting_cancelled_notifications(monkeypatch):
    pending = []
    monkeypatch.setattr(dispatch, "post", pending.append)
    channel = dispatch.Channel()
    channel.connect(lambda: channel.disconnect(cancelled))
    cancelled = channel.connect(lambda: None, mode="queued")
    channel.emit()
    assert not pending


def test_bind_receiver_once_per_delivery(monkeypatch):
    resolved, pending = [], []
    original = dispatch.Subscription.resolve

    def track(sub):
        resolved.append(sub)
        return original(sub)

    class Receiver:
        calls = 0

        def receive(self):
            self.calls += 1

    monkeypatch.setattr(dispatch.Subscription, "resolve", track)
    monkeypatch.setattr(dispatch, "post", pending.append)
    owner = Receiver()
    channel = dispatch.Channel()
    direct = channel.connect(owner.receive, mode="direct")
    queued = channel.connect(owner.receive, mode="queued")
    channel.emit()
    assert owner.calls == 1
    pending.pop()()
    assert owner.calls == 2
    assert resolved == [direct, queued]


def test_cancelled_deadlines_are_compacted_and_not_attached():
    loop = dispatch.MainLoop()
    first = loop.later(1000, lambda: None)
    for _ in range(5000):
        loop.later(60000, lambda: None).cancel()
    second = loop.later(2000, lambda: None)
    assert len(loop._timers) < 256
    installed = []
    detach = loop.attach(SimpleNamespace(schedule=lambda delay, handle: installed.append(handle)))
    detach()
    assert installed == [first, second]


def test_wait_skips_cancelled_timer_even_before_due():
    loop = dispatch.MainLoop()
    seen = []
    loop.later(60000, lambda: seen.append("cancelled")).cancel()
    loop.post(lambda: seen.append("done"))
    assert loop.wait(lambda: bool(seen), 1000)
    assert seen == ["done"]
    assert not loop._timers
