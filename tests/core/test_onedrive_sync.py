"""离线验证个人云同步，不使用真实账户。"""
import json
import threading
import time
from unittest.mock import Mock

import httpx
import pytest

from plugins.integrations.sync import onedrive as od
from plugins.integrations.sync.config_sync import ConfigSyncService


def test_legacy_account_is_not_exported(tmp_path):
    path = tmp_path / "app.config"
    meta = {"entries": {"OldAccount.Token": {"t": 2}, "PersonalInfo.Nickname": {"t": 1}, "UI.Theme": {"t": 3}}}
    path.write_text(json.dumps({"OldAccount": {"Token": "old-private"}, "PersonalInfo": {"Nickname": "private"},
                                "UI": {"Theme": "light"}, "System": {"SyncMeta": json.dumps(meta)}}), encoding="utf8")
    before = path.read_bytes()
    data = json.loads(ConfigSyncService._sync_config_bytes(path))
    assert set(data) == {"UI", "System"}
    assert set(json.loads(data["System"]["SyncMeta"])["entries"]) == {"UI.Theme"}
    assert path.read_bytes() == before


def test_authenticated_encryption():
    blob = od.seal(b"private", "password-for-test", "config")
    assert b"private" not in blob
    assert od.unseal(blob, "password-for-test", "config") == b"private"
    for password, path in [("other", "config"), ("password-for-test", "other")]:
        with pytest.raises(od.OneDriveError):
            od.unseal(blob, password, path)
    with pytest.raises(od.OneDriveError):
        od.unseal(blob[:-1] + bytes([blob[-1] ^ 1]), "password-for-test", "config")


def drive(client):
    return od.OneDrive(client, od.Account("app", "root", "password-for-test", "refresh", "access", time.time() + 3600))


@pytest.mark.parametrize("existing", [False, True])
def test_concurrent_commit_refused(existing):
    calls = []
    def handle(request):
        calls.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, json={"folder": {}, "id": "slot", "eTag": "v1", "description": "blob-" + "a" * 32}) if existing else httpx.Response(404)
        if request.method == "PUT":
            assert b"private" not in request.content
            return httpx.Response(201, json={"id": "candidate"})
        if request.method == "PATCH":
            assert request.headers["if-match"] == "v1"
            return httpx.Response(412)
        if request.method == "POST":
            assert json.loads(request.content)["@microsoft.graph.conflictBehavior"] == "fail"
            return httpx.Response(409)
        assert request.method == "DELETE" and request.url.path.endswith("/candidate")
        return httpx.Response(204)

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        assert drive(client).put("a", b"private", "v1" if existing else None) == (False, None)
    assert calls == ["GET", "PUT", "PATCH" if existing else "POST", "DELETE"]


def test_unknown_remote_is_not_empty():
    def handle(request):
        assert request.method == "GET"
        return httpx.Response(503)
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(od.OneDriveError):
            drive(client).put("a", b"private", None)


def test_callback_uses_localhost_desktop_redirect(monkeypatch):
    import base64
    import hashlib
    from concurrent.futures import ThreadPoolExecutor
    from urllib.parse import parse_qs, urlsplit

    cancel = threading.Event()
    captured = {}

    def exchange(client, client_id, **params):
        captured.update(params)
        return {"access_token": "access"}

    def redirect_browser(redirect, state):
        try:
            with httpx.Client(trust_env=False, timeout=3) as browser:
                assert browser.get(redirect, params={"code": "wrong", "state": "bad"}).status_code == 400
                assert browser.get(redirect, params={"code": "valid", "state": state}).status_code == 200
        except Exception:
            cancel.set()
            raise

    def open_browser(url):
        q = parse_qs(urlsplit(url).query)
        redirect = q["redirect_uri"][0]
        assert urlsplit(redirect).hostname == "localhost"
        assert q["code_challenge_method"] == ["S256"]
        captured["redirect"] = redirect
        captured["challenge"] = q["code_challenge"][0]
        captured["response"] = pool.submit(redirect_browser, redirect, q["state"][0])
        return True

    monkeypatch.setattr(od.webbrowser, "open", open_browser)
    monkeypatch.setattr(od, "_request_token", exchange)
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert od._authorize(Mock(), "app-id", cancel)["access_token"] == "access"
        captured["response"].result(timeout=5)
    assert captured["code"] == "valid"
    assert captured["redirect_uri"] == captured["redirect"]
    digest = hashlib.sha256(captured["code_verifier"].encode()).digest()
    assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == captured["challenge"]


def test_frozen_reads_publisher_resource_only(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(od, "sys", SimpleNamespace(frozen=True))
    monkeypatch.setattr(od, "__file__", str(tmp_path / "onedrive.py"))
    monkeypatch.setenv("DRIFOX_ONEDRIVE_CLIENT_ID", "00000000-0000-4000-8000-000000000001")
    assert not od.default_client_id()
    app_id = "00000000-0000-4000-8000-000000000002"
    (tmp_path / "onedrive_client_id.txt").write_bytes(app_id.encode())
    assert od.default_client_id() == app_id


def test_cancel_does_not_exchange_code(monkeypatch):
    cancel = threading.Event()
    cancel.set()
    monkeypatch.setattr(od.webbrowser, "open", lambda url: True)
    client = Mock()
    with pytest.raises(od.OneDriveError, match="取消"):
        od._authorize(client, "app", cancel)
    client.post.assert_not_called()


def test_probe_rejects_unconditional_writes():
    backend = drive(Mock())
    backend._create = Mock(side_effect=[httpx.Response(201, json={"id": "trial", "description": "original", "eTag": "a"}), httpx.Response(409)])
    backend._patch = Mock(side_effect=[httpx.Response(200, json={"description": "current", "eTag": "b"}), httpx.Response(200)])
    backend._cleanup = Mock()
    with pytest.raises(od.OneDriveError, match="并发"):
        backend.probe()
    backend._cleanup.assert_called_once_with("trial")
