"""仅用合成授权结果测试桌面账户能力。"""

import threading
from types import SimpleNamespace
from unittest.mock import Mock

from plugins.integrations.sync import desktop


def test_profile_excludes_private_account_and_secret_material(monkeypatch):
    from plugins.qt_frontend.dependencies import personal_sync

    cfg = Mock(secrets_locked=True, _secret_password="private", _cipher_backup={"id": "private"})
    cfg.personal_cloud_connected.value = True
    cfg.llm_saved_providers.value = {"id": {"API_KEY": "private", "config_id": "id", "name": "first"}}
    cfg.personal_nickname.value = "me"
    cfg.secret_mode.value = "password"
    cfg.personal_cloud_auto.value = True
    account = SimpleNamespace(login="me", provider="GitHub", token="private")
    service = SimpleNamespace(profile=account, avatar=b"avatar", _state="idle")
    monkeypatch.setattr(desktop, "base_settings", lambda: cfg)
    monkeypatch.setattr(desktop, "_service", lambda: service)
    view = personal_sync.profile()
    assert "private" not in repr(view)
    assert view["login"] == "me" and view["secretKeyCount"] == view["cipherCount"] == 1
    cfg.personal_cloud_connected.value = False
    assert personal_sync.identity()["avatar"] is None


def test_cancellation_after_authorization_before_commit(monkeypatch):
    cfg = Mock()
    cfg.personal_cloud_connected.value = False
    service = Mock()
    cancel = threading.Event()
    results = []
    ready = threading.Event()
    queue = []

    def post(fn):
        queue.append(fn)
        ready.set()

    monkeypatch.setattr(desktop, "base_settings", lambda: cfg)
    monkeypatch.setattr(desktop, "_service", lambda: service)
    monkeypatch.setattr(desktop, "dispatch", SimpleNamespace(post=post))
    monkeypatch.setattr(desktop, "secret_store", SimpleNamespace(SecretStore=lambda: SimpleNamespace(available=True)))
    monkeypatch.setattr(desktop, "login_options", lambda: {"GitHub": True})
    monkeypatch.setattr(desktop.repository, "authorize", lambda *args: SimpleNamespace(token="private"))
    desktop.login("GitHub", cancel, Mock(), results.append)
    assert ready.wait(3)
    cancel.set()
    queue.pop()()
    assert results == ["已取消登录。"]
    service.connect_account.assert_not_called()


def test_subscription_release_and_exit_keep_binding(monkeypatch):
    from plugins.foundation.infra.dispatch import Channel

    service = Mock(stateChanged=Channel(), profileChanged=Channel(), settingsRestored=Channel(), syncDone=Channel())
    monkeypatch.setattr(desktop, "_service", lambda: service)
    seen = []
    stop = desktop.subscribe(changed=seen.append, done=lambda ok, msg: seen.append(msg))
    service.stateChanged.emit("idle")
    service.syncDone.emit(True, "ok")
    stop()
    stop()
    service.stateChanged.emit("error")
    assert seen == ["idle", "ok"]
    desktop.shutdown()
    service.disable.assert_called_once_with(clear_state=False)
