import base64
import json
from urllib.parse import parse_qs
from unittest.mock import Mock

import httpx
import pytest

from plugins.integrations.sync.repository import Account, Repository, SyncError, encode, transfer


@pytest.mark.parametrize("provider", ["Gitee", "GitHub"])
def test_private_preferences_only(provider, tmp_path):
    writes = []

    def handle(req):
        assert req.url.host in ("gitee.com", "api.github.com")
        if req.url.path.endswith("/DriFox_settings"):
            return httpx.Response(200, json={"full_name": "user/DriFox_settings", "private": True})
        assert req.url.path.endswith("/app.config")
        if req.method == "GET":
            return httpx.Response(404)
        assert req.method == ("POST" if provider == "Gitee" else "PUT")
        if provider == "Gitee":
            form = parse_qs(req.content.decode())
            assert form["access_token"] == ["fake"] and not req.url.query
            content = form["content"][0]
        else:
            content = json.loads(req.content)["content"]
        writes.append(json.loads(base64.b64decode(content)))
        return httpx.Response(201, json={"content": {"sha": "new"}})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        repo = Repository(client, Account(provider, "user", "fake"))
        transfer(repo, {"UI": {"FontSize": 2}, "Patch": {"GitHub/Token": "private"},
                        "LLM": {"SavedProviders": {"secret": "never"}}, "PersonalInfo": {"Nickname": "local"}}, tmp_path / "base")
    assert writes == [{"UI": {"FontSize": 2}, "PersonalInfo": {"Nickname": "local"}}]


def test_github_create_private_after_missing():
    client = Mock()
    client.request.side_effect = [httpx.Response(404), httpx.Response(201, json={
        "private": True, "full_name": "demo/DriFox_settings"})]
    Repository(client, Account("GitHub", "demo", "fake")).ensure_private(create=True)
    call = client.request.call_args
    assert call.args == ("POST", "https://api.github.com/user/repos")
    assert call.kwargs["json"]["private"] is True


def test_github_create_denied():
    client = Mock()
    client.request.side_effect = [httpx.Response(404), httpx.Response(403, json={
        "message": "Resource not accessible by integration"})]
    with pytest.raises(SyncError, match="403.*POST /user/repos.*Resource not accessible by integration.*DriFox_settings"):
        Repository(client, Account("GitHub", "demo", "fake")).ensure_private(create=True)
    assert client.request.call_count == 2


def test_gitee_existing_revision_uses_default_branch():
    def respond(req):
        if req.method == "GET":
            return httpx.Response(200, json={"private": True, "full_name": "demo/DriFox_settings",
                                             "default_branch": "main"})
        assert req.method == "PUT" and not req.url.query
        form = parse_qs(req.content.decode())
        assert form["branch"] == ["main"] and form["sha"] == ["old"]
        assert form["access_token"] == ["fake"]
        assert base64.b64decode(form["content"][0]) == b"{}"
        return httpx.Response(200, json={"content": {"sha": "updated"}})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        assert Repository(client, Account("Gitee", "demo", "fake")).write(b"{}", "old") == "updated"


def test_gitee_rate_limit_stops_requests():
    client = Mock()
    client.request.return_value = httpx.Response(429, headers={"Retry-After": "180"})
    repo = Repository(client, Account("Gitee", "demo", "fake"))
    for _ in range(2):
        with pytest.raises(SyncError, match="限流"):
            repo.read()
    client.request.assert_called_once()


def test_noop_and_conflict(tmp_path):
    repo = Mock()
    base = tmp_path / "base"
    base.write_bytes(encode({"UI": {"FontSize": 1}}))
    repo.read.return_value = encode({"UI": {"FontSize": 2}}), "v2"
    assert transfer(repo, {"UI": {"FontSize": 1}}, base) == {"UI": {"FontSize": 2}}
    # 两端都改过同一项：取云端，本地值留档，同步继续（不再抛错卡死）
    assert transfer(repo, {"UI": {"FontSize": 3}}, base) == {"UI": {"FontSize": 2}}
    archived = json.loads(sorted((tmp_path / "conflicts").glob("*-local.json"))[-1].read_bytes())
    assert archived == {"UI.FontSize": 3}
    repo.write.assert_not_called()


def test_collection_edits_on_both_sides_are_both_kept(tmp_path):
    """两端各改 Tools.Toggles 的不同键：元素级合并，不再整块报冲突。"""
    repo = Mock()
    base = tmp_path / "base"
    base.write_bytes(encode({"Tools": {"Toggles": {"a": True, "b": True}}}))
    repo.read.return_value = encode({"Tools": {"Toggles": {"a": True, "b": False}}}), "v2"
    merged = transfer(repo, {"Tools": {"Toggles": {"a": False, "b": True}}}, base)
    assert merged["Tools"]["Toggles"] == {"a": False, "b": False}
    repo.write.assert_called_once()
    assert not (tmp_path / "conflicts").exists()


def test_collection_same_key_conflict_takes_remote_and_archives_local(tmp_path):
    """同一元素两端改成不同值：取云端，本地值留档，同步继续。"""
    repo = Mock()
    base = tmp_path / "base"
    base.write_bytes(encode({"Tools": {"PermissionPolicy": {"shell": "ask"}}}))
    repo.read.return_value = encode({"Tools": {"PermissionPolicy": {"shell": "deny"}}}), "v2"
    merged = transfer(repo, {"Tools": {"PermissionPolicy": {"shell": "allow"}}}, base)
    assert merged["Tools"]["PermissionPolicy"] == {"shell": "deny"}
    archived = list((tmp_path / "conflicts").glob("*-local.json"))
    assert len(archived) == 1
    assert json.loads(archived[0].read_bytes()) == {"Tools.PermissionPolicy.shell": "allow"}


def test_list_collection_keeps_both_sides_additions(tmp_path):
    """list 型集合：两端各自新增的元素都保留。"""
    repo = Mock()
    base = tmp_path / "base"
    base.write_bytes(encode({"Plugin": {"EnabledPlugins": ["a"]}}))
    repo.read.return_value = encode({"Plugin": {"EnabledPlugins": ["a", "b"]}}), "v2"
    merged = transfer(repo, {"Plugin": {"EnabledPlugins": ["a", "c"]}}, base)
    assert set(merged["Plugin"]["EnabledPlugins"]) == {"a", "b", "c"}
    repo.write.assert_called_once()


def test_two_devices_edit_different_toggles_and_converge(tmp_path):
    """复现线上症状：A 端同步后 B 端再同步，不再报「两端均有修改」。"""
    base = tmp_path / "base"
    base.write_bytes(encode({"Tools": {"Toggles": {"a": True, "b": True}}}))
    cloud = {"payload": encode({"Tools": {"Toggles": {"a": True, "b": True}}}), "version": "v1"}

    def repo():
        m = Mock()
        m.read.side_effect = lambda: (cloud["payload"], cloud["version"])

        def write(payload, version):
            cloud["payload"], cloud["version"] = payload, "v2"

        m.write.side_effect = write
        return m

    transfer(repo(), {"Tools": {"Toggles": {"a": True, "b": False}}}, base)
    merged = transfer(repo(), {"Tools": {"Toggles": {"a": False, "b": True}}}, base)
    assert merged["Tools"]["Toggles"] == {"a": False, "b": False}




@pytest.mark.parametrize("mode", ["keyring", "none"])
def test_non_password_modes_sync_every_provider_key(mode, tmp_path):
    from plugins.integrations.sync.repository import preferences

    key = "fictional-provider-key"
    source = {
        "General": {"SecretMode": mode},
        "LLM": {
            "SavedProviders": {
                "codebuddy": {"config_id": "codebuddy", "provider_name": "CodeBuddy", "API_KEY": key},
                "other": {"config_id": "other", "provider_name": "Other", "API_KEY": "second-test-key"},
            }
        },
    }
    payload = encode(preferences(source))
    repo = Mock()
    repo.read.return_value = None, None

    transfer(repo, preferences(source), tmp_path / f"{mode}-base")

    uploaded = repo.write.call_args.args[0]
    records = json.loads(uploaded)["LLM"]["SavedProviders"]
    assert records["codebuddy"]["API_KEY"] == key
    assert records["other"]["API_KEY"] == "second-test-key"


@pytest.mark.parametrize("delete_side", ["local", "cloud"])
def test_provider_deletion_propagates_from_either_device(delete_side, tmp_path):
    from plugins.integrations.sync.repository import preferences

    provider = {
        "config_id": "provider-id",
        "provider_name": "demo",
        "API_URL": "https://example.org/v1",
        "API_KEY": "provider-key",
    }
    base_data = {
        "General": {"SecretMode": "none"},
        "LLM": {"SavedProviders": {"provider-id": provider}},
    }
    base = tmp_path / delete_side
    base.write_bytes(encode(base_data))
    cloud_data = base_data if delete_side == "local" else {
        "General": {"SecretMode": "none"},
        "LLM": {"SavedProviders": {}},
    }
    repo = Mock()
    repo.read.return_value = (encode(cloud_data), "v1")
    local = base_data if delete_side == "cloud" else {
        "General": {"SecretMode": "none"},
        "LLM": {"SavedProviders": {}},
    }

    merged = transfer(repo, preferences(local), base)

    assert merged.get("LLM", {}).get("SavedProviders", {}) == {}
    if delete_side == "local":
        assert json.loads(repo.write.call_args.args[0]).get("LLM", {}).get("SavedProviders", {}) == {}


@pytest.mark.parametrize("delete_side", ["local", "cloud"])
def test_provider_deletion_is_applied_to_settings(qtbot, monkeypatch, tmp_path, delete_side):
    from plugins.integrations.sync import config_sync as cs
    from plugins.integrations.sync.provider_vault import ProviderVault
    from plugins.integrations.sync.repository import preferences
    from plugins.foundation.utils.config import Settings

    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(Settings, "_closing_down", False)
    svc = cs.ConfigSyncService.get_instance()
    cfg = Settings.get_instance()
    config_path = tmp_path / "app.config"
    monkeypatch.setattr(cfg, "file", config_path)
    monkeypatch.setattr(cfg.secret_mode, "value", "none")
    monkeypatch.setattr(cfg, "_secret_password", "")
    monkeypatch.setattr(cfg, "_cipher_backup", {})
    monkeypatch.setattr(cfg, "_secrets_locked", False)
    monkeypatch.setattr(cfg, "_provider_vault_ciphertext", "")
    monkeypatch.setattr(cfg.llm_saved_providers, "value", {})
    provider = {
        "config_id": "provider-id",
        "provider_name": "demo",
        "API_URL": "https://example.org/v1",
        "API_KEY": "provider-key",
    }
    base_data = {
        "General": {"SecretMode": "none"},
        "LLM": {"SavedProviders": {"provider-id": provider}},
    }
    config_path.write_text(json.dumps(base_data), encoding="utf-8")
    svc._config_path = config_path
    svc._sync_base_dir = tmp_path / "cache" / "preferences_base"
    svc._drive = Mock()
    svc._generation = 1
    cfg.llm_saved_providers.value = {} if delete_side == "local" else {"provider-id": dict(provider)}
    local = preferences(cfg.toDict())
    cloud_data = base_data if delete_side == "local" else {
        "General": {"SecretMode": "none"},
        "LLM": {"SavedProviders": {}},
    }
    repo = Mock()
    repo.read.return_value = (encode(cloud_data), "cloud-v1")
    svc._drive = repo
    base = tmp_path / "cache" / "preferences_base" / "base.json"
    base.parent.mkdir(parents=True, exist_ok=True)
    base.write_bytes(encode(base_data))
    vault = ProviderVault(cfg)
    result = transfer(repo, local, base, vault)

    try:
        svc._finish_preferences(1, (local, vault), result, "")
        assert cfg.llm_saved_providers.value == {}
        assert svc._initial_sync_completed is True
    finally:
        svc.disable()


@pytest.mark.parametrize("delete_side", ["local", "cloud"])
def test_concurrent_provider_delete_and_edit_converges_to_cloud(delete_side, tmp_path):
    from plugins.integrations.sync.repository import preferences

    provider = {
        "config_id": "provider-id",
        "provider_name": "before",
        "API_URL": "https://example.org/v1",
        "API_KEY": "provider-key",
    }
    base_data = {
        "General": {"SecretMode": "none"},
        "LLM": {"SavedProviders": {"provider-id": provider}},
    }
    base = tmp_path / f"delete-edit-{delete_side}"
    base.write_bytes(encode(base_data))
    if delete_side == "local":
        local = {"General": {"SecretMode": "none"}, "LLM": {"SavedProviders": {}}}
        cloud = {
            "General": {"SecretMode": "none"},
            "LLM": {"SavedProviders": {"provider-id": {**provider, "provider_name": "cloud-edit"}}},
        }
    else:
        local = {
            "General": {"SecretMode": "none"},
            "LLM": {"SavedProviders": {"provider-id": {**provider, "provider_name": "local-edit"}}},
        }
        cloud = {"General": {"SecretMode": "none"}, "LLM": {"SavedProviders": {}}}
    repo = Mock()
    repo.read.return_value = (encode(cloud), "v2")

    merged = transfer(repo, preferences(local), base)

    records = merged.get("LLM", {}).get("SavedProviders", {})
    if delete_side == "local":
        assert records["provider-id"]["provider_name"] == "cloud-edit"
    else:
        assert records == {}
    archive = sorted((tmp_path / f"delete-edit-{delete_side}").parent.joinpath("conflicts").glob("*-local.json"))
    assert archive
    saved_conflicts = json.loads(archive[-1].read_bytes())
    assert "LLM.SavedProviders.provider-id" in saved_conflicts


def test_two_devices_merge_different_provider_fields(tmp_path):
    from plugins.integrations.sync.repository import preferences

    original = {
        "config_id": "provider-id",
        "provider_name": "demo",
        "API_URL": "https://old.example.org/v1",
        "API_KEY": "old-key",
        "模型列表": ["model-a"],
    }
    base_data = {
        "General": {"SecretMode": "none"},
        "LLM": {"SavedProviders": {"provider-id": original}},
    }
    base = tmp_path / "provider-fields-base"
    base.write_bytes(encode(base_data))
    cloud = {
        "payload": encode(
            {
                "General": {"SecretMode": "none"},
                "LLM": {
                    "SavedProviders": {
                        "provider-id": {
                            **original,
                            "provider_name": "cloud-name",
                            "模型列表": ["model-a", "model-b"],
                        }
                    }
                },
            }
        ),
        "version": "v2",
    }
    repo = Mock()
    repo.read.side_effect = lambda: (cloud["payload"], cloud["version"])
    repo.write.side_effect = lambda payload, _version: cloud.update(payload=payload, version="v3")
    local = {
        "General": {"SecretMode": "none"},
        "LLM": {
            "SavedProviders": {
                "provider-id": {
                    **original,
                    "API_URL": "https://local.example.org/v1",
                    "API_KEY": "local-key",
                }
            }
        },
    }

    merged = transfer(repo, preferences(local), base)
    record = merged["LLM"]["SavedProviders"]["provider-id"]
    assert record["provider_name"] == "cloud-name"
    assert record["模型列表"] == ["model-a", "model-b"]
    assert record["API_URL"] == "https://local.example.org/v1"
    assert record["API_KEY"] == "local-key"

def test_model_overrides_merge_per_model_and_field(tmp_path):
    base_data = {
        "LLM": {
            "ModelOverrides": {
                "model-a": {"思考等级": "medium", "temperature": 0.2},
                "model-b": {"思考模式": True},
            }
        }
    }
    base = tmp_path / "base"
    base.write_bytes(encode(base_data))
    cloud = {"payload": encode(base_data), "version": "v1"}

    def make_repo():
        repo = Mock()
        repo.read.side_effect = lambda: (cloud["payload"], cloud["version"])

        def write(payload, version):
            assert version == cloud["version"]
            cloud["payload"] = payload
            cloud["version"] = "v2"

        repo.write.side_effect = write
        return repo

    transfer(
        make_repo(),
        {
            "LLM": {
                "ModelOverrides": {
                    "model-a": {"思考等级": "high", "temperature": 0.2},
                    "model-b": {"思考模式": True},
                    "model-c": {"max_tokens": 8000},
                }
            }
        },
        base,
    )
    merged = transfer(
        make_repo(),
        {
            "LLM": {
                "ModelOverrides": {
                    "model-a": {"思考等级": "medium", "temperature": 0.7},
                    "model-b": {"思考模式": False},
                    "model-d": {"思考等级": "low"},
                }
            }
        },
        base,
    )
    assert merged["LLM"]["ModelOverrides"] == {
        "model-a": {"思考等级": "high", "temperature": 0.7},
        "model-b": {"思考模式": False},
        "model-c": {"max_tokens": 8000},
        "model-d": {"思考等级": "low"},
    }



def test_model_override_deletion_and_same_field_conflict(tmp_path):
    base_data = {
        "LLM": {
            "ModelOverrides": {
                "model-a": {"思考等级": "medium", "temperature": 0.3},
                "model-b": {"max_tokens": 4000},
            }
        }
    }
    base = tmp_path / "model-overrides-delete-base"
    base.write_bytes(encode(base_data))
    repo = Mock()
    repo.read.return_value = (
        encode(
            {
                "LLM": {
                    "ModelOverrides": {
                        "model-a": {"思考等级": "high", "temperature": 0.3},
                        "model-b": {"max_tokens": 4000},
                    }
                }
            }
        ),
        "v2",
    )
    local = {
        "LLM": {
            "ModelOverrides": {
                "model-a": {"temperature": 0.3},
                "model-b": {"max_tokens": 8000},
            }
        }
    }

    merged = transfer(repo, local, base)

    assert merged["LLM"]["ModelOverrides"] == {
        "model-a": {"思考等级": "high", "temperature": 0.3},
        "model-b": {"max_tokens": 8000},
    }
    archive = list((tmp_path / "model-overrides-delete-base").parent.joinpath("conflicts").glob("*-local.json"))
    assert archive
    assert json.loads(archive[-1].read_bytes()) == {
        "LLM.ModelOverrides.model-a.思考等级": None,
    }

@pytest.mark.parametrize("local_mode,cloud_mode", [("none", "keyring"), ("keyring", "none")])
def test_cloud_secret_mode_uses_secret_migration_path(qtbot, monkeypatch, tmp_path, local_mode, cloud_mode):
    from plugins.integrations.sync import config_sync as cs
    from plugins.integrations.sync.provider_vault import ProviderVault
    from plugins.integrations.sync.repository import preferences
    from plugins.foundation.utils import secret_store as ss
    from plugins.foundation.utils.config import Settings

    class MemorySecretStore:
        available = True
        values = {}

        def set(self, name, value):
            self.values[name] = value
            return True

        def get(self, name):
            return self.values.get(name, "")

        def delete(self, name):
            self.values.pop(name, None)

    monkeypatch.setattr(ss, "SecretStore", MemorySecretStore)
    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(Settings, "_closing_down", False)
    svc = cs.ConfigSyncService.get_instance()
    cfg = Settings.get_instance()
    config_path = tmp_path / "app.config"
    monkeypatch.setattr(cfg, "file", config_path)
    monkeypatch.setattr(cfg.secret_mode, "value", local_mode)
    monkeypatch.setattr(cfg, "_secret_password", "")
    monkeypatch.setattr(cfg, "_cipher_backup", {})
    monkeypatch.setattr(cfg, "_secrets_locked", False)
    monkeypatch.setattr(cfg, "_provider_vault_ciphertext", "")
    monkeypatch.setattr(
        cfg.llm_saved_providers,
        "value",
        {
            "local-id": {
                "config_id": "local-id",
                "provider_name": "demo",
                "API_URL": "https://example.org/v1",
                "API_KEY": "local-key-for-test",
            }
        },
    )
    config_path.write_text("{}", encoding="utf-8")
    svc._config_path = config_path
    svc._sync_base_dir = tmp_path / "cache" / "preferences_base"
    svc._drive = Mock()
    svc._generation = 1
    local = preferences(cfg.toDict())
    result = json.loads(json.dumps(local))
    result.setdefault("General", {})["SecretMode"] = cloud_mode
    result["LLM"]["SavedProviders"]["local-id"]["API_KEY"] = "cloud-key-for-test"
    vault = ProviderVault(cfg)

    try:
        svc._finish_preferences(1, (local, vault), result, "")
        assert cfg.secret_mode.value == cloud_mode
        assert cfg.llm_saved_providers.value["local-id"]["API_KEY"] == "cloud-key-for-test"
        disk_key = json.loads(config_path.read_bytes())["LLM"]["SavedProviders"]["local-id"]["API_KEY"]
        if cloud_mode == "keyring":
            assert MemorySecretStore.values["provider/local-id"] == "cloud-key-for-test"
            assert disk_key == ""
        else:
            assert disk_key == "cloud-key-for-test"
    finally:
        svc.disable()


def test_empty_cloud_password_mode_migrates_without_unlock_prompt(qtbot, monkeypatch, tmp_path):
    from plugins.integrations.sync import config_sync as cs
    from plugins.integrations.sync.provider_vault import ProviderVault
    from plugins.integrations.sync.repository import preferences
    from plugins.foundation.utils.config import Settings

    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(Settings, "_closing_down", False)
    svc = cs.ConfigSyncService.get_instance()
    cfg = Settings.get_instance()
    config_path = tmp_path / "app.config"
    monkeypatch.setattr(cfg, "file", config_path)
    monkeypatch.setattr(cfg.secret_mode, "value", "keyring")
    monkeypatch.setattr(cfg, "_secret_password", "")
    monkeypatch.setattr(cfg, "_cipher_backup", {})
    monkeypatch.setattr(cfg, "_secrets_locked", False)
    monkeypatch.setattr(cfg, "_provider_vault_ciphertext", "")
    monkeypatch.setattr(cfg, "_pending_cloud_secret_mode", "")
    monkeypatch.setattr(cfg.llm_saved_providers, "value", {})
    config_path.write_text("{}", encoding="utf-8")
    svc._config_path = config_path
    svc._sync_base_dir = tmp_path / "cache" / "preferences_base"
    svc._drive = Mock()
    svc._generation = 1
    local = preferences(cfg.toDict())
    result = json.loads(json.dumps(local))
    result.setdefault("General", {})["SecretMode"] = "password"
    vault = ProviderVault(cfg)

    try:
        svc._finish_preferences(1, (local, vault), result, "")
        assert svc._initial_sync_completed is True
        assert cfg.secret_mode.value == "password"
        assert cfg.secrets_locked is False
        assert cfg._pending_cloud_secret_mode == ""
        assert cfg._secret_password == ""
    finally:
        svc.disable()


def test_new_device_unlocks_password_vault_and_restores_provider_keys(qtbot, monkeypatch, tmp_path):
    from plugins.integrations.sync import config_sync as cs
    from plugins.integrations.sync.provider_vault import VAULT, ProviderVault
    from plugins.integrations.sync.repository import preferences
    from plugins.foundation.utils.config import Settings
    from plugins.foundation.utils.secret_store import encrypt_secret, is_ciphertext

    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(Settings, "_closing_down", False)
    svc = cs.ConfigSyncService.get_instance()
    cfg = Settings.get_instance()
    config_path = tmp_path / "app.config"
    monkeypatch.setattr(cfg, "file", config_path)
    monkeypatch.setattr(cfg.secret_mode, "value", "keyring")
    monkeypatch.setattr(cfg, "_secret_password", "")
    monkeypatch.setattr(cfg, "_cipher_backup", {})
    monkeypatch.setattr(cfg, "_secrets_locked", False)
    monkeypatch.setattr(cfg, "_provider_vault_ciphertext", "")
    monkeypatch.setattr(cfg, "_pending_cloud_secret_mode", "")
    monkeypatch.setattr(cfg.llm_saved_providers, "value", {})
    config_path.write_text("{}", encoding="utf-8")

    cloud_key = "cloud-provider-key-for-test"
    cloud_metadata = {
        "config_id": "cloud-id",
        "provider_name": "CodeBuddy",
        "API_URL": "https://example.org/v1",
        "模型名称": "reasoning-model",
    }
    cloud_payload = encode(
        {
            "General": {"SecretMode": "password"},
            "LLM": {"SavedProviders": {"cloud-id": cloud_metadata}},
        },
        encrypt_secret(json.dumps({VAULT: {"cloud-id": cloud_key}}), "shared-test-password"),
    )
    repo = Mock()
    repo.read.return_value = cloud_payload, "cloud-v1"
    repo.write.return_value = "cloud-v1"
    svc._config_path = config_path
    svc._sync_base_dir = tmp_path / "cache" / "preferences_base"
    svc._drive = repo
    svc._generation = 1

    try:
        first_local = preferences(cfg.toDict())
        first_vault = ProviderVault(cfg)
        first_result = transfer(repo, first_local, svc._sync_base_dir / "base.json", first_vault)
        svc._finish_preferences(1, (first_local, first_vault), first_result, "")
        assert cfg.secrets_locked is True
        assert cfg.secret_mode.value == "password"
        assert cfg.unlock_secrets("wrong-test-password") is False
        assert cfg.secrets_locked is True
        assert cfg.unlock_secrets("shared-test-password") is True
        assert cfg.secret_mode.value == "password"

        provider = next(iter(cfg.llm_saved_providers.value.values()))
        assert provider["provider_name"] == "CodeBuddy"
        assert provider["模型名称"] == "reasoning-model"
        assert provider["API_KEY"] == cloud_key
        disk = json.loads(config_path.read_bytes())
        disk_provider = next(iter(disk["LLM"]["SavedProviders"].values()))
        assert is_ciphertext(disk_provider["API_KEY"])
        assert cloud_key.encode() not in config_path.read_bytes()
    finally:
        svc.disable()


def test_keyring_machine_with_stale_ciphertext_defers_password_mode(qtbot, monkeypatch, tmp_path):
    """本机 keyring 模式残留跨设备密文时，云端 password 模式必须延迟迁移而不是同步失败。"""
    from plugins.integrations.sync import config_sync as cs
    from plugins.integrations.sync.provider_vault import VAULT, ProviderVault
    from plugins.integrations.sync.repository import preferences
    from plugins.foundation.utils.config import Settings
    from plugins.foundation.utils.secret_store import encrypt_secret, is_ciphertext

    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(Settings, "_closing_down", False)
    svc = cs.ConfigSyncService.get_instance()
    cfg = Settings.get_instance()
    config_path = tmp_path / "app.config"
    monkeypatch.setattr(cfg, "file", config_path)
    monkeypatch.setattr(cfg.secret_mode, "value", "keyring")
    monkeypatch.setattr(cfg, "_secret_password", "")
    monkeypatch.setattr(cfg, "_cipher_backup", {})
    monkeypatch.setattr(cfg, "_secrets_locked", False)
    monkeypatch.setattr(cfg, "_provider_vault_ciphertext", "")
    monkeypatch.setattr(cfg, "_pending_cloud_secret_mode", "")
    monkeypatch.setattr(cfg, "_pending_cloud_provider_records", None)
    monkeypatch.setattr(cfg.preferences_base_hash, "value", "")
    monkeypatch.setattr(
        cfg.llm_saved_providers,
        "value",
        {
            "local-id": {
                "config_id": "local-id",
                "provider_name": "demo",
                "API_URL": "https://example.org/v1",
                "API_KEY": encrypt_secret("stale-key", "other-device-password"),
            }
        },
    )
    config_path.write_text("{}", encoding="utf-8")

    cloud_key = "cloud-provider-key-for-test"
    cloud_payload = encode(
        {
            "General": {"SecretMode": "password"},
            "LLM": {
                "SavedProviders": {
                    "local-id": {
                        "config_id": "local-id",
                        "provider_name": "demo",
                        "API_URL": "https://example.org/v1",
                    }
                }
            },
        },
        encrypt_secret(json.dumps({VAULT: {"local-id": cloud_key}}), "shared-test-password"),
    )
    repo = Mock()
    repo.read.return_value = cloud_payload, "cloud-v1"
    repo.write.return_value = "cloud-v1"
    svc._config_path = config_path
    svc._sync_base_dir = tmp_path / "cache" / "preferences_base"
    svc._drive = repo
    svc._generation = 1
    local = preferences(cfg.toDict())
    vault = ProviderVault(cfg)
    result = transfer(repo, local, svc._sync_base_dir / "base.json", vault, expected_base="")

    try:
        svc._finish_preferences(1, (local, vault), result, "")
        assert svc._initial_sync_completed is True
        assert svc._state == "idle"
        assert cfg.secret_mode.value == "keyring"
        assert cfg.secrets_locked is True
        assert cfg._pending_cloud_secret_mode == "password"
        assert cfg.unlock_secrets("shared-test-password") is True
        assert cfg.secret_mode.value == "password"
        assert cfg.llm_saved_providers.value["local-id"]["API_KEY"] == cloud_key
        disk = json.loads(config_path.read_bytes())
        assert is_ciphertext(disk["LLM"]["SavedProviders"]["local-id"]["API_KEY"])
    finally:
        svc.disable()


@pytest.mark.parametrize("cloud_mode", ["keyring", "none"])
def test_locked_password_machine_adopts_cloud_plaintext_key_and_mode(qtbot, monkeypatch, tmp_path, cloud_mode):
    from plugins.integrations.sync import config_sync as cs
    from plugins.integrations.sync.provider_vault import ProviderVault
    from plugins.integrations.sync.repository import preferences
    from plugins.foundation.utils import secret_store as ss
    from plugins.foundation.utils.config import Settings
    from plugins.foundation.utils.secret_store import is_ciphertext

    class MemorySecretStore:
        available = True
        values = {}

        def set(self, name, value):
            self.values[name] = value
            return True

        def get(self, name):
            return self.values.get(name, "")

        def delete(self, name):
            self.values.pop(name, None)
            return True

    monkeypatch.setattr(ss, "SecretStore", MemorySecretStore)
    monkeypatch.setattr(Settings, "_closing_down", False)
    monkeypatch.setattr(Settings, "_migrate_saved_providers", staticmethod(lambda *a, **k: False))
    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    svc = cs.ConfigSyncService.get_instance()
    cfg = Settings.get_instance()
    config_path = tmp_path / "app.config"
    monkeypatch.setattr(cfg, "file", config_path)
    monkeypatch.setattr(cfg.secret_mode, "value", "password")
    monkeypatch.setattr(cfg, "_secret_password", "old-device-password")
    monkeypatch.setattr(cfg, "_cipher_backup", {})
    monkeypatch.setattr(cfg, "_secrets_locked", False)
    monkeypatch.setattr(cfg, "_provider_vault_ciphertext", "")
    monkeypatch.setattr(cfg, "_pending_cloud_secret_mode", "")
    local_provider = {
        "config_id": "local-id",
        "provider_name": "demo",
        "API_URL": "https://example.org/v1",
        "API_KEY": "old-local-key",
    }
    monkeypatch.setattr(cfg.llm_saved_providers, "value", {"local-id": local_provider})
    cfg.save()
    local_ciphertext = json.loads(config_path.read_bytes())["LLM"]["SavedProviders"]["local-id"]["API_KEY"]
    assert is_ciphertext(local_ciphertext)

    cfg.llm_saved_providers.value["local-id"]["API_KEY"] = ""
    cfg._secret_password = ""
    cfg._cipher_backup = {"local-id": local_ciphertext}
    cfg._secrets_locked = True
    svc._config_path = config_path
    svc._sync_base_dir = tmp_path / "cache" / "preferences_base"
    svc._drive = Mock()
    svc._generation = 1
    local = preferences(cfg.toDict())
    cloud_payload = encode(
        {
            "General": {"SecretMode": cloud_mode},
            "LLM": {
                "SavedProviders": {
                    "local-id": {
                        **local_provider,
                        "API_KEY": "new-cloud-key",
                    }
                }
            },
        }
    )
    repository = Mock()
    repository.read.return_value = cloud_payload, "cloud-v1"
    vault = ProviderVault(cfg)
    result = transfer(repository, local, tmp_path / "transfer-base", vault)
    svc._drive = repository

    try:
        svc._finish_preferences(1, (local, vault), result, "")
        assert cfg.secrets_locked is True
        assert cfg._pending_cloud_secret_mode == cloud_mode
        assert cfg.unlock_secrets("old-device-password") is True
        assert cfg.secret_mode.value == cloud_mode
        assert cfg.llm_saved_providers.value["local-id"]["API_KEY"] == "new-cloud-key"
        disk_key = json.loads(config_path.read_bytes())["LLM"]["SavedProviders"]["local-id"]["API_KEY"]
        if cloud_mode == "keyring":
            assert MemorySecretStore.values["provider/local-id"] == "new-cloud-key"
            assert disk_key == ""
        else:
            assert disk_key == "new-cloud-key"
    finally:
        svc.disable()

def test_password_sync_without_password_preserves_plaintext_key(qtbot, monkeypatch, tmp_path):
    from plugins.integrations.sync import config_sync as cs
    from plugins.integrations.sync.provider_vault import ProviderVault
    from plugins.integrations.sync.repository import preferences
    from plugins.foundation.utils.config import Settings
    from plugins.foundation.utils.secret_store import is_ciphertext

    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(Settings, "_closing_down", False)
    svc = cs.ConfigSyncService.get_instance()
    cfg = Settings.get_instance()
    config_path = tmp_path / "app.config"
    monkeypatch.setattr(cfg, "file", config_path)
    monkeypatch.setattr(cfg.secret_mode, "value", "password")
    monkeypatch.setattr(cfg, "_secret_password", "")
    monkeypatch.setattr(cfg, "_cipher_backup", {})
    monkeypatch.setattr(cfg, "_secrets_locked", False)
    monkeypatch.setattr(cfg, "_provider_vault_ciphertext", "")
    monkeypatch.setattr(cfg, "_pending_cloud_secret_mode", "")
    monkeypatch.setattr(cfg.llm_saved_providers, "value", {
        "local-id": {
            "config_id": "local-id",
            "provider_name": "demo",
            "API_URL": "https://example.org/v1",
            "API_KEY": "legacy-key-for-test",
        }
    })
    monkeypatch.setattr(cfg.llm_notify_enabled, "value", False)
    config_path.write_text(json.dumps({
        "General": {"SecretMode": "password"},
        "LLM": {"SavedProviders": cfg.llm_saved_providers.value},
    }), encoding="utf-8")
    svc._config_path = config_path
    svc._sync_base_dir = tmp_path / "cache" / "preferences_base"
    svc._drive = Mock()
    svc._generation = 1
    local = preferences(cfg.toDict())
    result = json.loads(json.dumps(local))
    result.setdefault("General", {})["SecretMode"] = "password"
    result.setdefault("LLM", {})["NotifyEnabled"] = True
    vault = ProviderVault(cfg)

    try:
        svc._finish_preferences(1, (local, vault), result, "")
        assert cfg.llm_saved_providers.value["local-id"]["API_KEY"] == "legacy-key-for-test"
        assert cfg.secrets_locked is True
        assert cfg._pending_cloud_secret_mode == "password"
        assert (
            json.loads(config_path.read_bytes())["LLM"]["SavedProviders"]["local-id"]["API_KEY"]
            == "legacy-key-for-test"
        )
        assert cfg.unlock_secrets("chosen-test-password") is True
        disk_key = json.loads(config_path.read_bytes())["LLM"]["SavedProviders"]["local-id"]["API_KEY"]
        assert is_ciphertext(disk_key)
    finally:
        svc.disable()

def test_reject_public_and_oversized():
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"private": False}))) as client:
        repo = Repository(client, Account("Gitee", "user", "fake"))
        with pytest.raises(SyncError, match="私有"):
            repo.read()
        with pytest.raises(SyncError, match="128"):
            repo.write(b"x" * 131073, None)


def test_manual_preferences_roundtrip(qtbot, monkeypatch, tmp_path):
    from plugins.integrations.sync import config_sync as cs
    from plugins.foundation.utils.config import Settings
    from plugins.integrations.sync.repository import preferences

    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    svc = cs.ConfigSyncService.get_instance()
    cfg = Settings.get_instance()
    # 此场景使用未锁定的空配置，不能继承上一个密码迁移场景留下的待解锁凭据。
    monkeypatch.setattr(cfg, "file", tmp_path / "app.config")
    monkeypatch.setattr(cfg, "_secrets_locked", False)
    monkeypatch.setattr(cfg, "_cipher_backup", {})
    monkeypatch.setattr(cfg, "_provider_vault_ciphertext", "")
    monkeypatch.setattr(cfg, "_pending_cloud_secret_mode", "")
    monkeypatch.setattr(cfg.llm_saved_providers, "value", {})
    monkeypatch.setattr(cfg, "save", Mock())
    monkeypatch.setattr(cfg.personal_cloud_auto, "value", False)
    monkeypatch.setattr(cfg.llm_notify_enabled, "value", False)
    assert preferences(cfg.toDict())["LLM"]["NotifyEnabled"] is False
    svc.enable(Account("GitHub", "tester", "dummy"))
    repo = svc._drive
    repo.read = Mock(return_value=(encode({"LLM": {"NotifyEnabled": True}}), "sha"))
    repo.write = Mock(return_value="changed")
    try:
        assert not svc._auto_timer.active and svc._watch_thread is None
        svc.set_auto(True)
        assert svc._auto_timer.interval_ms == 3600000
        svc.set_auto(False)
        with qtbot.waitSignal(svc.syncDone, timeout=4000) as done:
            svc.request_sync()
            svc.request_sync()
        assert done.args[0], done.args
        assert cfg.llm_notify_enabled.value is True
        repo.read.assert_called_once()
        assert repo.write.call_args.args[1] == "sha"
        assert (svc._sync_base_dir / "base.json").exists()
    finally:
        svc.disable()


def test_github_device_flow(monkeypatch):
    from plugins.integrations.sync import repository as repo

    cancel = Mock()
    cancel.is_set.return_value = cancel.wait.return_value = False
    messages = []
    opened = []
    monkeypatch.setattr(repo.webbrowser, "open", lambda url: opened.append(url) or True)
    responses = iter([{"device_code": "dummy", "user_code": "ABC", "expires_in": 90},
                      {"error": "authorization_pending"}, {"error": "slow_down"}, {"access_token": "test"}])
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=next(responses)))) as client:
        assert repo._github(client, "app", cancel, messages.append)["access_token"] == "test"
    assert "ABC" in messages[0] and cancel.wait.call_args.args == (10,)
    assert opened == ["https://github.com/login/device?user_code=ABC"]


def test_gitee_loopback_state(monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from urllib.parse import parse_qs, urlsplit
    from plugins.integrations.sync import repository as repo

    monkeypatch.setenv("DRIFOX_GITEE_EXCHANGE_URL", "https://example.org/exchange")
    monkeypatch.setattr(repo, "_exchange", lambda _, grant: grant)
    def browser(url):
        q = parse_qs(urlsplit(url).query)
        def callback():
            with httpx.Client(trust_env=False, timeout=4) as c:
                assert c.get(repo.CALLBACK, params={"state": "invalid"}).status_code == 400
                assert c.get(repo.CALLBACK, params={"state": q["state"][0], "code": "demo"}).status_code == 200
        futures.append(pool.submit(callback))
        return True
    futures = []
    monkeypatch.setattr(repo.webbrowser, "open", browser)
    with ThreadPoolExecutor(max_workers=1) as pool:
        assert repo._gitee(None, "app", threading.Event(), lambda _: None)["code"] == "demo"
        futures[0].result(timeout=5)


def test_provider_move_and_relaunch(tmp_path):
    from plugins.integrations.sync.repository import preferences, restore_providers
    from plugins.foundation.utils.config import Settings
    from types import SimpleNamespace

    info = {"provider_name": "demo", "name": "A", "API_URL": "https://api.example.org/v1",
            "模型名称": "x", "模型列表": ["x", "y"], "模型关闭列表": ["y"], "API_KEY": "local-test-only",
            "extra_headers": {"Authorization": "not-for-cloud"}, "config_id": "local-id"}
    source = {"LLM": {"SavedProviders": {"a": info, "b": {**info, "name": "B", "config_id": "remote-id"}}},
              "General": {"DefaultWorkspacesDir": "D:/local", "SecretMode": "none"},
              "MCP": {"Servers": ["private"]}, "PersonalInfo": {"Nickname": "here"}}
    payload = encode(source)
    assert b"local-test-only" in payload and b"not-for-cloud" in payload
    assert b'"local-id"' in payload and b'"remote-id"' in payload
    assert set(json.loads(payload)) == {"General", "LLM", "PersonalInfo"}
    repo = Mock()
    repo.read.return_value = payload, "v1"
    result = transfer(repo, {}, tmp_path / "base")
    incoming = result["LLM"]["SavedProviders"]
    assert len(incoming) == 2
    restored = restore_providers({}, incoming)
    assert all(item["API_KEY"] == "local-test-only" and item["模型关闭列表"] == ["y"] for item in restored.values())
    assert all(item["extra_headers"] == {"Authorization": "not-for-cloud"} for item in restored.values())
    cfg = SimpleNamespace(llm_saved_providers=SimpleNamespace(value=restored),
                          llm_selected_model=SimpleNamespace(value=""), save=Mock())
    assert set(restored) == {"local-id", "remote-id"}
    assert Settings._migrate_saved_providers(cfg) is False
    assert len(cfg.llm_saved_providers.value) == 2
    assert preferences(source) == result
    updated = restore_providers({"local-id": {**info, "API_KEY": "other-local"}}, incoming)
    assert updated["local-id"]["API_KEY"] == "local-test-only" and len(updated) == 2
    repo.write.assert_not_called()


@pytest.mark.parametrize("url", ["http://localhost:1234", "https://192.168.1.3/v1", "https://foo.local/api",
                                 "https://example.org/v1?key=private", "https://u:p@example.org/api", "file:///D:/model"])
def test_sync_all_provider_endpoints(url):
    from plugins.integrations.sync.repository import sync_providers
    assert sync_providers({"x": {"provider_name": "demo", "API_URL": url}})["x"]["API_URL"] == url


def test_sync_new_provider_into_settings(qtbot, monkeypatch, tmp_path):
    from plugins.integrations.sync import config_sync as cs
    from plugins.foundation.utils.config import Settings

    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    svc = cs.ConfigSyncService.get_instance()
    cfg = Settings.get_instance()
    monkeypatch.setattr(cfg, "save", Mock())
    monkeypatch.setattr(cfg.llm_saved_providers, "value", {})
    monkeypatch.setattr(cfg.default_workspaces_dir, "value", "D:/this-device")
    info = {"provider_name": "demo", "API_URL": "https://api.example.org/v1", "模型列表": ["chat"]}
    svc.enable(Account("GitHub", "tester", "dummy"))
    svc._drive.read = Mock(return_value=(encode({"LLM": {"SavedProviders": {"x": info}}}), "v1"))
    svc._drive.write = Mock(return_value="v2")
    try:
        with qtbot.waitSignal(svc.syncDone, timeout=4000) as done:
            svc.request_sync()
        assert done.args[0], done.args
        assert next(iter(cfg.llm_saved_providers.value.values()))["模型列表"] == ["chat"]
        assert cfg.default_workspaces_dir.value == "D:/this-device"
        cfg.save.assert_called()
    finally:
        svc.disable()


def test_password_sync_roundtrip(qtbot, monkeypatch, tmp_path):
    from plugins.integrations.sync import config_sync as cs
    from plugins.integrations.sync.provider_vault import VAULT
    from plugins.foundation.utils.config import Settings
    from plugins.foundation.utils.secret_store import is_ciphertext

    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    svc = cs.ConfigSyncService.get_instance()
    cfg = Settings.get_instance()
    monkeypatch.setattr(cfg, "file", tmp_path / "app.config")
    monkeypatch.setattr(cfg.secret_mode, "value", "password")
    monkeypatch.setattr(cfg, "_secret_password", "test-passphrase-only")
    monkeypatch.setattr(cfg, "_secrets_locked", False)
    monkeypatch.setattr(cfg, "_cipher_backup", {})
    monkeypatch.setattr(cfg, "_suppress_save_reason", "")
    monkeypatch.setattr(cfg.secret_kdf_salt, "value", "")
    info = {"provider_name": "demo", "API_URL": "https://example.org/v1", "API_KEY": "fictional-test-key"}
    monkeypatch.setattr(cfg.llm_saved_providers, "value", {"one": info})
    svc.enable(Account("GitHub", "tester", "dummy"))
    repo = svc._drive
    repo.read = Mock(return_value=(None, None))
    repo.write = Mock(return_value="sha")

    def sync():
        with qtbot.waitSignal(svc.syncDone, timeout=5000) as done:
            svc.request_sync()
        return done.args

    try:
        assert sync()[0]
        payload = repo.write.call_args.args[0]
        assert is_ciphertext(json.loads(payload)[VAULT])
        assert b"fictional-test-key" not in payload and b"test-passphrase-only" not in payload
        assert b"fictional-test-key" not in (svc._sync_base_dir / "base.json").read_bytes()
        repo.read.return_value = payload, "sha"
        repo.write.reset_mock()
        svc._sync_base_dir = tmp_path / "second"
        cfg.llm_saved_providers.value = {}
        cfg._secret_password = "wrong"
        assert not sync()[0] and not cfg.llm_saved_providers.value
        cfg._secret_password = "test-passphrase-only"
        restored = sync()
        assert restored[0], restored
        assert next(iter(cfg.llm_saved_providers.value.values()))["API_KEY"] == "fictional-test-key"
        disk = cfg.file.read_bytes()
        assert b"fictional-test-key" not in disk
        assert is_ciphertext(next(iter(json.loads(disk)["LLM"]["SavedProviders"].values()))["API_KEY"])
        # 恢复时远端内容已一致就不会回写，下一轮仍应读取原来的远端数据。
        if repo.write.called:
            repo.read.return_value = repo.write.call_args.args[0], "sha"
        repo.write.reset_mock()
        assert sync()[0]
        repo.write.assert_not_called()
    finally:
        svc.disable()


@pytest.mark.parametrize("mode", ["none", "keyring"])
def test_preserve_ciphertext_without_importing(mode, tmp_path):
    from types import SimpleNamespace
    from plugins.integrations.sync.provider_vault import VAULT, ProviderVault
    from plugins.foundation.utils.secret_store import encrypt_secret

    cfg = SimpleNamespace(secret_mode=SimpleNamespace(value=mode))
    vault = ProviderVault(cfg)
    repo = Mock()
    blob = encrypt_secret("test", "ignored")
    repo.read.return_value = encode({}, blob), "v1"
    transfer(repo, {"UI": {"FontSize": 2}}, tmp_path / "base", vault)
    assert json.loads(repo.write.call_args.args[0])[VAULT] == blob
    assert not vault.restored


def test_conflicting_keys_include_login_provider_keys(tmp_path):
    from types import SimpleNamespace
    from plugins.integrations.sync.provider_vault import ProviderVault
    from plugins.integrations.sync.repository import preferences

    records = {
        "one": {"provider_name": "demo", "API_URL": "https://example.org", "API_KEY": "first"},
        "two": {"provider_name": "demo-oauth", "API_URL": "https://example.org", "API_KEY": "skip"},
    }
    cfg = SimpleNamespace(
        secret_mode=SimpleNamespace(value="password"),
        secrets_locked=False,
        _secret_password="example",
        llm_saved_providers=SimpleNamespace(value=records),
    )
    local = preferences({"LLM": {"SavedProviders": records}})
    vault = ProviderVault(cfg)
    assert list(vault.local.values()) == ["first", "skip"]
    repo = Mock()
    repo.read.return_value = None, None
    transfer(repo, local, tmp_path / "first", vault)
    repo.read.return_value = repo.write.call_args.args[0], "v1"
    repo.write.reset_mock()
    records["one"]["API_KEY"] = "second"
    with pytest.raises(SyncError, match="两端不同"):
        transfer(repo, local, tmp_path / "second", ProviderVault(cfg))
    repo.write.assert_not_called()
    cfg.secrets_locked = True
    locked = ProviderVault(cfg)
    assert not locked.password and not locked.local


def test_publisher_oauth_readiness(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from plugins.integrations.sync import repository as repo

    monkeypatch.setattr(repo, "__file__", str(tmp_path / "repository.py"))
    monkeypatch.setattr(repo, "sys", SimpleNamespace(frozen=True))
    monkeypatch.setattr(repo, "_BUILTIN_OAUTH", {
        "GITEE_CLIENT_ID": "built-in-gitee",
        "GITEE_CLIENT_SECRET": "built-in-secret",
        "GITHUB_CLIENT_ID": "built-in-github",
    })
    monkeypatch.setenv("DRIFOX_GITEE_CLIENT_SECRET", "built-in-secret")
    resource = tmp_path / "sync_oauth.json"
    assert repo.login_available("Gitee") and repo.login_available("GitHub")
    assert repo.setting("GITEE_CLIENT_ID") == "built-in-gitee"
    assert repo.setting("GITHUB_CLIENT_ID") == "built-in-github"
    public = {"GITEE_CLIENT_ID": "app", "GITHUB_CLIENT_ID": "app"}
    resource.write_bytes(json.dumps(public).encode())
    assert repo.login_available("GitHub") and repo.login_available("Gitee")
    assert repo.setting("GITEE_CLIENT_SECRET") == "built-in-secret"
    for endpoint in ["http://example.org", "https://", "https://user@example.org", "https://[bad"]:
        public["GITEE_EXCHANGE_URL"] = endpoint
        resource.write_bytes(json.dumps(public).encode())
        assert not repo.login_available("Gitee")
    public["GITEE_EXCHANGE_URL"] = "https://example.org/exchange"
    resource.write_bytes(json.dumps(public).encode())
    assert repo.login_available("Gitee")
    resource.write_bytes(b"not-json")
    assert repo.login_available("GitHub")


@pytest.mark.parametrize("name", ["Gitee", "GitHub"])
def test_oauth_connection_uses_provider_grant(monkeypatch, name):
    import threading
    from plugins.integrations.sync import repository as repo

    calls = []
    def respond(req):
        calls.append(req.method)
        assert req.url.scheme == "https"
        if name == "GitHub":
            assert not req.url.query
        if name == "Gitee" and req.method == "GET":
            assert req.headers["authorization"] == "Bearer demo-test" and not req.url.query
        elif name == "Gitee":
            assert parse_qs(req.content.decode())["access_token"] == ["demo-test"] and not req.url.query
        else:
            assert req.headers["authorization"] == "Bearer demo-test"
        if req.url.path.endswith("/user"):
            return httpx.Response(200, json={"login": "demo", "avatar_url": "https://example.org/avatar"})
        if req.method == "POST":
            assert parse_qs(req.content.decode())["private"] == ["true"]
        elif name == "Gitee":
            return httpx.Response(404)
        return httpx.Response(200, json={"private": True, "full_name": "demo/DriFox_settings"})

    client = httpx.Client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(repo.httpx, "Client", lambda **kw: client)
    monkeypatch.setattr(repo, "login_available", lambda _: True)
    monkeypatch.setattr(repo, "setting", lambda _: "app-id")
    grant = Mock(return_value={"access_token": "demo-test"})
    monkeypatch.setattr(repo, "_github" if name == "GitHub" else "_gitee", grant)
    account = repo.authorize(name, threading.Event(), lambda _: None)
    grant.assert_called_once()
    assert account.login == "demo" and account.provider == name
    assert account.avatar.endswith("/avatar") and "demo-test" not in repr(account)
    assert repo.Account.load(account.dump()) == account
    assert calls == (["GET", "GET", "POST"] if name == "Gitee" else ["GET", "GET"])


@pytest.mark.parametrize("private,owner,ok", [(True, "demo", True), (False, "demo", False), (True, "other", False)])
def test_github_existing_repo_no_creation(private, owner, ok):
    client = Mock()
    client.request.return_value = httpx.Response(200, json={"private": private, "full_name": f"{owner}/DriFox_settings"})
    repo = Repository(client, Account("GitHub", "demo", "fake"))
    if ok:
        repo.ensure_private(create=True)
    else:
        with pytest.raises(SyncError, match="私有仓库"):
            repo.ensure_private(create=True)
    client.request.assert_called_once()
    assert client.request.call_args.args[0] == "GET"


def test_empty_base_hash_ignores_stale_snapshot_on_new_bind(tmp_path):
    """没有本机成功同步标记时，旧缓存不能被当成删除意图。"""
    from plugins.integrations.sync.repository import preferences

    base = {
        "General": {"SecretMode": "keyring"},
        "UI": {"FontSize": "2"},
        "LLM": {
            "SavedProviders": {
                str(i): {"config_id": str(i), "provider_name": f"p{i}", "API_KEY": f"k{i}"}
                for i in range(10)
            },
            "ModelOverrides": {str(i): {"思考等级": "high"} for i in range(3)},
        },
    }
    remote = {
        "General": {"SecretMode": "keyring"},
        "UI": {"FontSize": "7"},
        "LLM": {
            "SavedProviders": {
                str(i): {"config_id": str(i), "provider_name": f"p{i}", "API_KEY": f"k{i}"}
                for i in range(13)
            },
            "ModelOverrides": {str(i): {"思考等级": "high"} for i in range(8)},
        },
    }
    repo = Mock()
    repo.read.return_value = encode(remote), "v1"
    path = tmp_path / "stale-base.json"
    path.write_bytes(encode(remote))
    merged = transfer(repo, preferences(base), path, expected_base="")
    assert len(merged["LLM"]["SavedProviders"]) == 13
    assert len(merged["LLM"]["ModelOverrides"]) == 8
    assert merged["UI"]["FontSize"] == "7"

def test_restored_old_config_does_not_erase_cloud(qtbot, monkeypatch, tmp_path):
    """Gitee 回归：旧 app.config 与较新的 base.json 不能配对做删除或模式降级。"""
    from plugins.integrations.sync import config_sync as cs
    from plugins.integrations.sync.provider_vault import VAULT
    from plugins.foundation.utils.config import Settings
    from plugins.foundation.utils.secret_store import encrypt_secret

    monkeypatch.setattr("plugins.foundation.utils.app_paths.get_app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(cs.ConfigSyncService, "_instance", None)
    cfg = Settings.get_instance()
    monkeypatch.setattr(cfg, "file", tmp_path / "app.config")
    monkeypatch.setattr(cfg.secret_mode, "value", "keyring")
    monkeypatch.setattr(cfg.ui_font_size, "value", "2")
    monkeypatch.setattr(cfg.preferences_base_hash, "value", "")
    monkeypatch.setattr(cfg, "_secret_password", "")
    monkeypatch.setattr(cfg, "_cipher_backup", {})
    monkeypatch.setattr(cfg, "_secrets_locked", False)
    monkeypatch.setattr(cfg, "_provider_vault_ciphertext", "")
    monkeypatch.setattr(cfg, "_pending_cloud_provider_records", None)
    monkeypatch.setattr(cfg, "_pending_cloud_secret_mode", "")
    rows = {str(i): {"config_id": str(i), "provider_name": f"demo-{i}"} for i in range(13)}
    models = {str(i): {"思考等级": "high"} for i in range(8)}
    monkeypatch.setattr(cfg.llm_saved_providers, "value", dict(list(rows.items())[:10]))
    monkeypatch.setattr(cfg.llm_model_overrides, "value", dict(list(models.items())[:3]))
    data = cfg.toDict()
    data["General"]["SecretMode"] = "password"
    data["UI"]["FontSize"] = "7"
    data["LLM"].update(SavedProviders=rows, ModelOverrides=models)
    blob = encrypt_secret(json.dumps({VAULT: {k: f"demo-{k}" for k in rows}}), "demo-password")
    payload = encode(data, blob)
    svc = cs.ConfigSyncService()
    svc._drive = Mock()
    svc._drive.read.return_value = payload, "before"
    svc._sync_base_dir.mkdir(parents=True)
    (svc._sync_base_dir / "base.json").write_bytes(payload)
    svc._set_state("idle")
    try:
        with qtbot.waitSignal(svc.syncDone, timeout=5000) as done:
            svc.request_sync()
        assert done.args[0], done.args
        svc._drive.write.assert_not_called()
        assert cfg.secret_mode.value == "password" and cfg.secrets_locked
        assert cfg.ui_font_size.value == "7"
        assert len(cfg.llm_saved_providers.value) == 13
        assert cfg.llm_model_overrides.value == models
    finally:
        svc.disable()


def test_conflicts_keep_each_local_version_in_same_second(tmp_path, monkeypatch):
    from plugins.integrations.sync import repository

    monkeypatch.setattr(repository.time, "strftime", lambda *_: "20261228-110100-")
    for value in ("warm", "neutral"):
        repository._archive_conflicts(tmp_path / "device", [("General.Theme", value)])
    copies = (tmp_path / "conflicts").glob("*-local.json")
    assert sorted(json.loads(p.read_bytes())["General.Theme"] for p in copies) == ["neutral", "warm"]


def test_conflict_backup_failure_stops_merge(tmp_path):
    base = tmp_path / "base"
    base.write_bytes(encode({"General": {"Theme": "light"}}))
    (tmp_path / "conflicts").touch()
    repo = Mock()
    repo.read.return_value = (encode({"General": {"Theme": "dark"}}), "rev")
    with pytest.raises(SyncError, match="无法保存冲突备份"):
        transfer(repo, {"General": {"Theme": "warm"}}, base)
    repo.write.assert_not_called()
    assert json.loads(base.read_bytes())["General"]["Theme"] == "light"
