"""只使用内存网络流验证 TLS 建连和请求的交接，禁止真实网络。"""

import ssl

import httpcore
import httpx
import pytest

from plugins.foundation.utils import model_http


class _Stream(httpcore.NetworkStream):
    def __init__(self, fail):
        self.fail = fail
        self.closed = False
        self.tls = False
        self.sent = []

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        assert ssl_context.verify_mode == ssl.CERT_REQUIRED and ssl_context.check_hostname
        assert server_hostname == "model.example"
        if self.fail:
            raise httpcore.ConnectError("unavailable")
        self.tls = True
        return self

    def write(self, buffer, timeout=None):
        self.sent.append((self.tls, bytes(buffer)))

    def read(self, max_bytes, timeout=None):
        if not self.tls:
            return b"HTTP/1.1 200 Connection established\r\n\r\n"
        return b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK"

    def get_extra_info(self, info):
        return False if info == "is_readable" else None

    def close(self):
        self.closed = True


@pytest.mark.parametrize("proxy", [None, "http://proxy.example:8123"])
@pytest.mark.parametrize("fail", [False, True])
def test_preconnect_never_submits_prompt_and_uses_same_pool(monkeypatch, proxy, fail):
    url = httpx.URL("https://model.example/v1")
    sockets = []

    def dial(host, port, **kwargs):
        assert (host, port) == (("proxy.example", 8123) if proxy else ("model.example", 443))
        sockets.append(_Stream(fail and not sockets))
        return sockets[-1]

    with model_http.instrument_client(httpx.Client(proxy=proxy, trust_env=False)) as client:
        pool = client._transport_for_url(url)._pool
        monkeypatch.setattr(pool._network_backend._inner, "connect_tcp", dial)
        assert model_http.preconnect_https(client, str(url)) is not fail
        assert len(sockets) == 1
        assert sockets[0].closed == fail
        handshake = b"".join(data for _, data in sockets[0].sent)
        if proxy:
            assert handshake.startswith(b"CONNECT model.example:443 HTTP/1.1")
        else:
            assert not handshake
        for _ in range(2):
            assert client.post(str(url) + "/chat/completions", content=b"message").text == "OK"
        assert len(sockets) == 1 + fail
        data = b"".join(part for secure, part in sockets[-1].sent if secure)
        assert data.count(b"POST /v1/chat/completions ") == data.count(b"message") == 2
    assert all(stream.closed for stream in sockets)


def test_preconnect_skips_non_tls_and_unsupported_pools(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected network")

    with model_http.instrument_client(httpx.Client(trust_env=False)) as client:
        pool = client._transport._pool
        monkeypatch.setattr(pool._network_backend, "connect_tcp", unexpected)
        assert not model_http.preconnect_https(client, "http://model.example/v1")
        pool._http2 = True
        assert not model_http.preconnect_https(client, "https://model.example/v1")


def test_sdk_import_overlaps_handshake_without_changing_request(monkeypatch):
    import threading

    from plugins.foundation.utils import http_client

    entered = threading.Event()
    release = threading.Event()
    active = []
    calls = []

    def preload():
        entered.set()
        if not release.wait(2):
            raise TimeoutError("SDK and TLS ran serially")

    def connect(client, url):
        active.append(entered.wait(1))
        release.set()
        return True

    def send(self, request):
        calls.append(request.read())
        return httpx.Response(200, json={"id": "test", "choices": []})

    monkeypatch.setattr(http_client, "_OPENAI_RESOURCES_LOADED", False)
    monkeypatch.setattr(http_client, "preload_openai_resources", preload)
    monkeypatch.setattr(model_http, "preconnect_https", connect)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    metrics = {}
    for preparation in (metrics, None):
        with http_client.build_openai_client(
            "test", "https://model.example/v1", timeout=2, preparation=preparation
        ) as client:
            client.chat.completions.create(
                model="fake", messages=[{"role": "user", "content": "test"}], prompt_cache_key="stable"
            )
    assert active == [True] and "preconnect_ms" in metrics
    assert len(calls) == 2 and calls[0] == calls[1]


@pytest.mark.parametrize(
    "key,host,ready", [(" ", "model.example", False), ("test", "127.0.0.1", False), ("test", "model.example", True)]
)
def test_skip_anonymous_local_and_warm_client(monkeypatch, key, host, ready):
    from plugins.foundation.utils import http_client

    monkeypatch.setattr(http_client, "_OPENAI_RESOURCES_LOADED", ready)
    monkeypatch.setattr(model_http, "preconnect_https", lambda *args: pytest.fail("unexpected connection"))
    with http_client.build_openai_client(key, f"https://{host}/v1", preparation={}):
        pass


def test_slow_turn_reuses_only_live_session_channel(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from plugins.model_backend.inference import warm_channels

    now = [0.0]
    monkeypatch.setattr(warm_channels, "time", SimpleNamespace(monotonic=lambda: now[0]))
    pool = warm_channels.IdleChannels()
    pair = (Mock(), Mock())
    pool.put("session", pair)
    now[0] = 32
    assert pool.take("session") is pair
    assert pool.take("session") is None
    pool.put("session", pair)
    now[0] += 56
    assert pool.take("session") is None
    for channel in pair:
        channel.close.assert_called_once()


def test_expired_request_stops_waiting_for_handshake(monkeypatch):
    from concurrent.futures import Future
    from unittest.mock import Mock

    from plugins.model_backend.contracts.request_control import RequestDeadline
    from plugins.model_backend.inference import warm_channels

    pending = Future()
    monkeypatch.setattr(warm_channels, "_start", lambda *args: pending)
    probe = Mock(settings={}, ws_url="")
    channels = warm_channels.WarmChannels("sid", {"API_URL": "https://model.example"}, "openai_chat", {}, False, probe)
    control = Mock()
    control.remaining.side_effect = [10, RequestDeadline("expired"), AssertionError("deadline ignored")]
    with pytest.raises(RequestDeadline, match="expired"):
        channels.take(channels.key, control)
    client = Mock()
    pending.set_result(client)
    client.close.assert_called_once()
