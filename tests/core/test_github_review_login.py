"""独立授权只请求设备码、交换授权和核对本人，不能创建云同步仓库。"""

from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from plugins.integrations.capabilities import github_login
from plugins.integrations.capabilities.github_review import bind
from plugins.integrations.sync import repository


class Store(dict):
    available = True

    def set(self, key, value):
        self[key] = value
        return True

    def delete(self, key):
        self.pop(key, None)


@pytest.fixture
def login(monkeypatch, tmp_path):
    store = Store()
    urls = []
    opened = []
    service = SimpleNamespace(_drive=None, _generation=0, _config_path=tmp_path / "settings")
    cancel = Mock()
    cancel.wait.return_value = cancel.is_set.return_value = False
    check = Mock()
    auth = github_login.ReviewLogin(service, "review", check)
    monkeypatch.setattr(auth, "_store", lambda: store)
    monkeypatch.setattr(repository.webbrowser, "open", opened.append)
    monkeypatch.setattr(github_login, "setting", lambda _: "fixture-client")
    monkeypatch.setattr(github_login, "login_available", lambda _: True)
    client = httpx.Client

    def handle(req):
        urls.append(req.url.path)
        if req.url.path == "/login/device/code":
            return httpx.Response(200, json={"device_code": "internal", "user_code": "TEST", "expires_in": 60})
        if req.url.path == "/login/oauth/access_token":
            return httpx.Response(200, json={"access_token": "fixture-grant"})
        assert req.headers["Authorization"] == "Bearer fixture-grant"
        assert req.url.path == "/user"
        return httpx.Response(200, json={"login": "tester", "id": 8})

    def create(**kwargs):
        return client(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(github_login.httpx, "Client", create)
    with create() as shared:
        service._get_http_client = lambda: shared
        yield bind(service, auth), store, cancel, check, urls, opened, service


def test_login_save_reuse_logout(login):
    call, store, cancel, check, urls, opened, service = login
    codes = []
    identity = call(action="login", cancel=cancel, progress=codes.append)
    assert opened == ["https://github.com/login/device?user_code=TEST"]
    assert codes == ["TEST"] and identity["login"] == "tester"
    assert "fixture-grant" not in str(identity)
    assert urls == ["/login/device/code", "/login/oauth/access_token", "/user"]
    assert call(action="saved") == identity and call() is None
    assert service._drive is None
    check.assert_called_once()
    assert call("/user", identity=identity)["status"] == 200
    assert call(action="logout", identity=identity)
    assert not store
    with pytest.raises(RuntimeError, match="登录已变化"):
        call("/user", identity=identity)
    assert len(urls) == 4


def test_cancel_before_authorization(login):
    call, store, cancel, check, urls, opened, _ = login
    cancel.wait.return_value = True
    with pytest.raises(RuntimeError):
        call(action="login", cancel=cancel, progress=lambda code: None)
    assert opened and urls == ["/login/device/code"] and not store
    check.assert_not_called()


def test_permission_changed_during_login(login):
    call, store, cancel, check, *_ = login
    check.side_effect = PermissionError("授权已撤回")
    with pytest.raises(PermissionError):
        call(action="login", cancel=cancel, progress=lambda code: None)
    assert not store


def test_no_keyring_no_authorization(login):
    call, store, cancel, _, urls, *_ = login
    store.available = False
    with pytest.raises(RuntimeError, match="密钥库"):
        call(action="login", cancel=cancel, progress=lambda code: None)
    assert not urls
