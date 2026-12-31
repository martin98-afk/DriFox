"""双向通道空闲、突发请求和关闭时的资源生命周期。"""

import gc
import queue
import socket
import threading
import weakref
from types import SimpleNamespace

import pytest

from drifox_zero import duplex
from drifox_zero.loaders._service_worker import encode, receive


@pytest.fixture
def endpoint():
    sock, peer = socket.socketpair()
    channel = duplex.DuplexChannel(sock, lambda op: None, lambda: None, post=lambda callback: callback())
    peer.settimeout(3)
    with peer:
        try:
            yield channel, peer
        finally:
            channel.close()
            channel.join()


def test_reader_releases_reply_before_waiting_for_more_data(endpoint, monkeypatch):
    class Payload(dict):
        pass

    channel, peer = endpoint
    refs = []
    waiting = threading.Event()

    def observe(*args, **kwargs):
        if refs:
            waiting.set()
        frame = receive(*args, **kwargs)
        frame["result"] = Payload(frame["result"])
        refs.append(weakref.ref(frame["result"]))
        return frame

    monkeypatch.setattr(duplex, "receive", observe)
    channel.start()
    results = []
    request = channel.submit("read", lambda reply: results.append(reply.result()["text"]))
    peer.sendall(encode({"reply": request, "result": {"text": "done"}}))
    assert waiting.wait(3)
    assert results == ["done"]
    gc.collect()
    assert refs[0]() is None


def test_pending_calls_share_a_timer_and_earlier_deadline_wakes_it(endpoint, monkeypatch):
    channel, peer = endpoint
    channel.start()
    started = []
    owner = threading.current_thread()
    start = threading.Thread.start

    def track(thread):
        if threading.current_thread() is owner:
            started.append(thread)
        return start(thread)

    monkeypatch.setattr(threading.Thread, "start", track)
    replies = queue.Queue()
    for _ in range(32):
        channel.submit("long", replies.put, timeout=30)
        receive(peer)
    short = channel.submit("short", replies.put, timeout=0.01)
    assert receive(peer)["request"] == short
    with pytest.raises(TimeoutError, match="short"):
        replies.get(timeout=3).result()
    peer.sendall(encode({"reply": short, "result": "late"}))
    peer.sendall(encode({"reply": 1, "result": "first"}))
    assert replies.get(timeout=3).result() == "first"
    channel.close()
    channel.join()
    assert len(started) <= 1
    assert all(not thread.is_alive() for thread in started)
    assert replies.qsize() == 31
    while not replies.empty():
        with pytest.raises(ConnectionError):
            replies.get_nowait().result()


@pytest.mark.parametrize("kind", [{"request": 1}, {}], ids=["request", "notification"])
def test_close_drops_queued_frames_without_waiting_for_event_loop(endpoint, monkeypatch, kind):
    class Request(dict):
        pass

    refs = []

    def observe(*args, **kwargs):
        frame = Request(receive(*args, **kwargs))
        refs.append(weakref.ref(frame))
        return frame

    monkeypatch.setattr(duplex, "receive", observe)
    channel, peer = endpoint
    callbacks = queue.Queue()
    channel.post = callbacks.put
    channel.start()
    peer.sendall(encode({**kind, "op": "ignored", "data": {}}))
    deliver = callbacks.get(timeout=3)
    channel.close()
    channel.join()
    gc.collect()
    assert refs[0]() is None
    deliver()


def test_owner_timeout_stops_pumping_even_with_pending_requests(endpoint, monkeypatch):
    channel, peer = endpoint
    callbacks = queue.Queue()
    channel.post = callbacks.put
    seen = []
    monkeypatch.setattr(duplex, "time", SimpleNamespace(monotonic=lambda: 2 * len(seen)))
    channel.handler = seen.append
    channel.start()
    for index in (1, 2):
        peer.sendall(encode({"request": index, "op": str(index), "data": {}}))
    deliver = [callbacks.get(timeout=3) for _ in range(2)]
    with pytest.raises(TimeoutError, match="outer"):
        channel.call("outer", timeout=1)
    assert seen == ["1"]
    for callback in deliver:
        callback()
    assert seen == ["1", "2"]


def test_nested_owner_call_does_not_consume_outer_reply(endpoint):
    channel, peer = endpoint
    callbacks = queue.Queue()
    channel.post = callbacks.put
    channel.handler = lambda op: channel.call("nested", timeout=3)
    channel.start()

    def answer():
        outer = receive(peer)
        peer.sendall(encode({"request": 1, "op": "callback", "data": {}}))
        nested = receive(peer)
        peer.sendall(encode({"reply": outer["request"], "result": "outer"}))
        peer.sendall(encode({"reply": nested["request"], "result": "nested"}))

    thread = threading.Thread(target=answer)
    thread.start()
    assert channel.call("outer", timeout=3) == "outer"
    assert receive(peer) == {"reply": 1, "result": "nested"}
    thread.join(3)
    assert not thread.is_alive()
    callbacks.get(timeout=3)()
    assert not channel.pending


def test_request_handler_can_close_without_attempting_a_reply(endpoint):
    channel, peer = endpoint
    callbacks = queue.Queue()
    channel.post = callbacks.put
    channel.handler = lambda op: channel.close()
    channel.start()
    peer.sendall(encode({"request": 1, "op": "stop", "data": {}}))
    callbacks.get(timeout=3)()
    assert channel.closed.is_set()


@pytest.mark.parametrize("fields", [{}, {"error": "RuntimeError"}])
def test_incomplete_reply_finishes_only_its_request(endpoint, fields):
    channel, peer = endpoint
    channel.start()
    replies = queue.Queue()
    first = channel.submit("read", replies.put)
    second = channel.submit("retry", replies.put)
    peer.sendall(encode({"reply": first, **fields}) + encode({"reply": second, "result": None}))
    with pytest.raises(ValueError, match="应答"):
        replies.get(timeout=3).result()
    assert replies.get(timeout=3).result() is None
    assert not channel.pending
