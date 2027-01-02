"""独立客户端的个人页登录、云端往返和重启，外部服务由临时目录模拟。"""

import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs

import httpx

import pytest


@pytest.mark.parametrize(("mode", "actions"), [
    ("password", ("upload", "bind", "restart")),
    ("none", ("upload", "bind", "restart")),
    ("keyring", ("upload", "bind", "restart")),
    ("password", ("switch", "cancel", "offline", "restart")),
    ("password", ("upload", "cancel", "retry", "restart")),
    ("password", ("upload", "manual", "restart")),
    ("password", ("upload", "bind", "edit", "pull")),
    ("none", ("upload", "bind", "edit", "pull")),
    ("keyring", ("upload", "bind", "edit", "pull")),
])
def test_new_device(tmp_path, mode, actions):
    for index, step in enumerate(actions):
        device = "second" if index and step != "pull" else "first"
        host = "github" if actions[-1] == "pull" else "gitee"
        subprocess.run(
            [sys.executable, "-m", "tests.widgets.test_sync_new_device", step, mode, host],
            cwd=Path(__file__).resolve().parents[2],
            env={**os.environ, "DRIFOX_DATA_DIR": str(tmp_path / device),
             "DRIFOX_TEST_CLOUD": str(tmp_path / "cloud.json")},
            timeout=30,
            check=True,
        )


def run_client(step, mode, host):
    from PyQt5.QtCore import QTimer
    from PyQt5.QtWidgets import QApplication

    app = QApplication([])
    from plugins.qt_frontend.dispatch import install_dispatcher

    install_dispatcher()
    from plugins.integrations.sync import config_sync, repository
    from plugins.integrations.sync.provider_vault import VAULT
    from plugins.foundation.utils import secret_store
    from plugins.foundation.utils.utils import get_app_data_dir

    root = get_app_data_dir()
    root.mkdir(parents=True, exist_ok=True)
    cloud = Path(os.environ["DRIFOX_TEST_CLOUD"])
    credentials = root / "credentials.json"

    class Store:
        available = True
        data = json.loads(credentials.read_bytes()) if credentials.exists() else {}

        def get(self, name):
            return self.data.get(name, "")

        def set(self, name, value):
            self.data[name] = value
            credentials.write_bytes(json.dumps(self.data).encode())
            return True

        def delete(self, name):
            self.data.pop(name, None)
            credentials.write_bytes(json.dumps(self.data).encode())
            return True

    def respond_http(request):
        if step == "offline":
            raise repository.SyncError("离线")
        assert request.url.host == ("gitee.com" if host == "gitee" else "api.github.com")
        name = "demo/DriFox_settings"
        if request.url.path.endswith("/repos/" + name):
            return httpx.Response(200, json={"private": True, "full_name": name, "default_branch": "main"})
        assert request.url.path.endswith("/contents/app.config")
        payload = cloud.read_bytes() if cloud.exists() else None
        sha = hashlib.sha256(payload).hexdigest() if payload else None
        if request.method == "GET":
            if not payload:
                return httpx.Response(404)
            return httpx.Response(200, json={"type": "file", "content": base64.b64encode(payload).decode(), "sha": sha})
        assert step not in ("cancel", "pull", "restart")
        if host == "gitee":
            body = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            assert body["branch"] == "main"
        else:
            body = json.loads(request.content)
        assert body.get("sha") == sha
        payload = base64.b64decode(body["content"])
        cloud.write_bytes(payload)
        return httpx.Response(200, json={"content": {"sha": hashlib.sha256(payload).hexdigest()}})

    secret_store.SecretStore = Store
    client = httpx.Client(transport=httpx.MockTransport(respond_http))
    config_sync.ConfigSyncService._get_http_client = lambda _: client
    repository.login_available = lambda _: True
    repository.authorize = lambda provider, *_: repository.Account(provider, "demo", "test")
    config_sync.ConfigSyncService._load_avatar = lambda *_: None
    from plugins.qt_frontend.widgets.cards.settings.personal_info_page import PersonalInfoPage
    from plugins.qt_frontend.widgets.cards.settings.secret_mode_card import SecretModeSettingCard
    from plugins.qt_frontend.widgets.secret_unlock_dialog import SecretPasswordSetupDialog, SecretUnlockDialog

    service = config_sync.ConfigSyncService.get_instance()
    page = PersonalInfoPage()
    page.resize(900, 700)
    page.bind_secret_mode_card(SecretModeSettingCard(page))
    page.show()
    cfg = page.cfg
    assert cfg.file == root / "app.config"
    password = "sample-password"
    keys = {"first": "test-a", "second": "test-b", "third": "test-c"}
    overrides = {"CodeBuddy||model-a": {"思考等级": "high", "声明_支持思考": True}, "Custom||model-b": {"温度": 0.4}}
    font = "7"
    if step in ("edit", "pull"):
        font = "4"
        keys["second"] = "changed-b"
        overrides["CodeBuddy||model-a"]["思考等级"] = "low"
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    # 聊天窗口的配置读取与信号链，省略无关的会话与窗口布局。
    window = OpenAIChatToolWindow.__new__(OpenAIChatToolWindow)
    window.cfg = cfg
    window._is_destroyed = False
    window._valid_configs = {}
    window._current_provider_name = window._current_model_name = ""
    window._model_selection_anchored = True
    window._pending_model_restore = None
    window._update_model_selector_btn = lambda: None
    window._refresh_context_usage_indicator = lambda: None

    def reload_models():
        window._model_configs_force_pass = True
        window._load_model_configs()

    reload_models()
    cfg.llm_saved_providers.valueChanged.connect(reload_models)
    dialogs = []
    results = []
    service.syncDone.connect(lambda ok, msg: results.append((ok, msg)))

    def respond():
        for dialog in app.allWidgets():
            if not dialog.isVisible() or dialog in dialogs:
                continue
            if isinstance(dialog, SecretPasswordSetupDialog):
                dialogs.append(dialog)
                dialog._new.setText(password)
                dialog._confirm.setText(password)
                dialog._confirm.returnPressed.emit()
            elif isinstance(dialog, SecretUnlockDialog):
                dialogs.append(dialog)
                if step == "cancel":
                    dialog.reject()
                    continue
                dialog._pwd.setText("wrong-one")
                dialog._pwd.returnPressed.emit()
                assert dialog._error.text() and dialog.isVisible() and cfg.secrets_locked
                dialog._pwd.setText(password)
                dialog._pwd.returnPressed.emit()

    timer = QTimer()
    timer.timeout.connect(respond)
    timer.start(30)

    def check():
        actual = {v["config_id"]: v["API_KEY"] for v in cfg.llm_saved_providers.value.values()}
        assert actual == keys, list(k for k, v in actual.items() if v)
        assert cfg.llm_model_overrides.value == overrides
        assert not cfg.secrets_locked
        assert cfg.secret_mode.value == mode
        assert cfg.ui_font_size.value == font
        for uid, key in keys.items():
            window._current_provider_name = uid
            window._current_model_name = "model-b" if uid == "third" else "model-a"
            config = window._get_current_model_config()
            assert config["API_KEY"] == key
            if uid != "third":
                assert config["思考等级"] == overrides["CodeBuddy||model-a"]["思考等级"]
            else:
                assert config["温度"] == 0.4
        disk = json.loads(cfg.file.read_bytes())
        assert disk["General"]["SecretMode"] == mode
        for row in disk["LLM"]["SavedProviders"].values():
            value = row["API_KEY"]
            if mode == "password":
                assert secret_store.decrypt_secret(value, password) == keys[row["config_id"]]
            else:
                assert value == ("" if mode == "keyring" else keys[row["config_id"]])

    from time import monotonic
    from PyQt5.QtTest import QTest

    def wait_sync():
        deadline = monotonic() + 6
        while monotonic() < deadline and (not results or service._state == "syncing" or
                (cfg.secrets_locked and (step != "cancel" or not dialogs))):
            QTest.qWait(40)
        assert results
        assert all(ok or (step == "offline" and msg == "离线") for ok, msg in results), results

    if step in ("edit", "pull"):
        if step == "edit":
            cfg.set(cfg.ui_font_size, font)
            cfg.set(cfg.llm_model_overrides, overrides)
            records = dict(cfg.llm_saved_providers.value)
            records["second"] = {**records["second"], "API_KEY": keys["second"]}
            cfg.set(cfg.llm_saved_providers, records, save=True)
        page.run_action("sync")
    elif step == "restart":
        check()
        assert service.resume_if_bound()
        if not cfg.personal_cloud_auto.value:
            page.run_action("sync")
    elif step == "offline":
        assert cfg.secrets_locked and cfg.secret_mode.value == "password"
        page.run_action("secretPassword")
        check()
    elif step == "retry":
        assert cfg.secrets_locked
        page.run_action("sync")
    else:
        assert cfg.secret_mode.value == "keyring"
        assert not cfg.llm_saved_providers.value
        if step == "manual":
            page.apply_value("auto", "false")
        if step in ("upload", "switch"):
            cfg.ui_font_size.value = "7"
            cfg.llm_saved_providers.value = {
                uid: {"config_id": uid, "API_KEY": key, "模型名称": "model-a",
                      "provider_name": "CodeBuddy" if uid != "third" else "Custom",
                      "API_URL": "https://example.org/v1" if uid != "third" else "http://localhost:1234/v1"}
                for uid, key in keys.items()
            }
            cfg.llm_model_overrides.value = overrides
            cfg.save()
            if step == "switch":
                page.run_action("gitee")
                wait_sync()
                results.clear()
            if mode == "password":
                page.run_action("secretPasswordMode")
            elif mode == "none":
                page.apply_value("secretToggle", "false")
            check()
        if step != "switch":
            page.run_action(host)

    wait_sync()
    data = json.loads(cloud.read_bytes())
    assert data["General"]["SecretMode"] == mode
    if mode == "password":
        assert json.loads(secret_store.decrypt_secret(data[VAULT], password))[VAULT] == keys
        assert all(key.encode() not in cloud.read_bytes() for key in keys.values())
    else:
        assert {k: v["API_KEY"] for k, v in data["LLM"]["SavedProviders"].items()} == keys
    enc = page.snapshot()["values"]["profile"]["encryption"]
    assert enc["mode"] == mode, (step, enc, results)
    assert len(dialogs) == int(mode == "password" and step not in ("restart", "edit", "pull"))
    assert data["UI"]["FontSize"] == font
    assert data["LLM"]["ModelOverrides"] == overrides
    if step == "cancel":
        assert enc["locked"] and cfg.ui_font_size.value == "7"
        assert json.loads(cfg.file.read_bytes())["System"]["PendingProviderKeys"] == data[VAULT]
    else:
        assert enc["keyCount"] == len(keys), (step, enc, results)
        check()
    service.disable(clear_state=False)
    client.close()
    timer.stop()
    page.close()
    from PyQt5 import sip

    sip.delete(page)


if __name__ == "__main__":
    run_client(*sys.argv[1:])
