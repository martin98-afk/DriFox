"""离线验证个人云同步，不使用真实账户。"""
import json
import threading
import time
from unittest.mock import Mock

import httpx
import pytest

from app.core.sync import onedrive as od
from app.core.sync.config_sync import ConfigSyncService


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
