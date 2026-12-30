"""云端换号、真实删除与密钥包恢复。"""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.conversation_engine.core.modelmeta.provider_profile import compute_provider_config_id
from plugins.foundation.utils.secret_store import decrypt_secret, encrypt_secret
from plugins.integrations.sync.provider_vault import VAULT, ProviderVault
from plugins.integrations.sync.repository import SyncError, encode, preferences, restore_providers, transfer


def _provider(key, name="OpenAI Codex (OAuth)"):
    row = {"provider_name": name, "API_KEY": key, "API_URL": "https://example.test/v1"}
    row["config_id"] = compute_provider_config_id(row)
    return row


def _settings(mode, *providers):
    return {"General": {"SecretMode": mode}, "LLM": {"SavedProviders": {p["config_id"]: p for p in providers}}}


def _vault(mode, local):
    return ProviderVault(
        SimpleNamespace(
            secret_mode=SimpleNamespace(value=mode),
            secrets_locked=False,
            _secret_password="test-only",
            llm_saved_providers=SimpleNamespace(value=local["LLM"]["SavedProviders"]),
        )
    )


@pytest.mark.parametrize("mode", ["password", "keyring", "none"])
def test_relogin_preserves_independent_logins_but_not_runtime_tokens(tmp_path, mode):
    first, second = _provider("local-credential"), _provider("cloud-credential")
    local, cloud = _settings(mode, first), _settings(mode, second)
    repo = Mock()
    path = tmp_path / "base.json"

    def snapshot(cfg):
        vault = _vault(mode, cfg)
        vault.merge(None, None)
        return encode(preferences(cfg), vault.blob)

    path.write_bytes(snapshot(local))
    repo.read.return_value = snapshot(cloud), "v2"
    vault = _vault(mode, local)
    result = transfer(repo, preferences(local), path, vault)
    payload = repo.write.call_args.args[0]
    records = result["LLM"]["SavedProviders"]
    assert set(records) == {first["config_id"], second["config_id"]}
    if mode == "password":
        assert b"local-credential" not in payload and b"cloud-credential" not in payload
        assert json.loads(decrypt_secret(vault.blob, "test-only"))[VAULT] == {
            first["config_id"]: first["API_KEY"],
            second["config_id"]: second["API_KEY"],
        }
    else:
        assert records[first["config_id"]] == first
        assert records[second["config_id"]] == second
    assert b"access_token" not in payload and b"refresh_token" not in payload
    path.write_bytes(payload)
    repo.reset_mock()
    repo.read.return_value = payload, "v3"
    assert transfer(repo, result, path, vault) == result
    repo.write.assert_not_called()


def test_explicit_delete_and_ordinary_key_replacement_still_sync(tmp_path):
    for name in ("Other", "OpenAI Codex (OAuth)"):
        first = _provider("local", name)
        local = _settings("none", first)
        cloud = _settings("none", *([_provider("new", name)] if name == "Other" else []))
        repo = Mock()
        path = tmp_path / "base"
        path.write_bytes(encode(local))
        repo.read.return_value = encode(cloud), "v2"
        result = transfer(repo, local, path)
        assert first["config_id"] not in result["LLM"]["SavedProviders"]


def test_protected_login_will_not_rebind_to_other_endpoint_or_secret():
    row = _provider("local")
    uid = row["config_id"]
    for field in ("API_URL", "API_KEY", "provider_name"):
        with pytest.raises(SyncError):
            restore_providers({uid: row}, {uid: {**row, field: "foreign"}}, remove_missing=True)
    assert restore_providers({uid: row}, {uid: {**row, "API_KEY": ""}})[uid] == row
    vault = _vault("password", _settings("password", row))
    before = encrypt_secret(json.dumps({VAULT: {uid: "local"}}), "test-only")
    after = encrypt_secret(json.dumps({VAULT: {uid: "new"}}), "test-only")
    with pytest.raises(SyncError):
        vault.merge(after, before)


def test_another_endpoint_or_account_name_is_not_a_relogin():
    old, new = _provider("first"), _provider("second")
    for field in ("API_URL", "name", "provider_name"):
        restored = restore_providers(
            {old["config_id"]: old}, {new["config_id"]: {**new, field: "different"}}, remove_missing=True
        )
        assert set(restored) == {new["config_id"]}


@pytest.mark.parametrize("name", ["CodeBuddy", "CodeBuddy International", "GitHub Copilot"])
def test_login_is_preserved_before_provider_warmup(tmp_path, monkeypatch, name):
    from drifox_zero.sdk import OAuthCache
    from plugins.conversation_engine.registries.provider_registry import ProviderRegistry

    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(ProviderRegistry, "peek", lambda *_: None)
    monkeypatch.setattr(ProviderRegistry, "ensure_loaded", lambda *_: pytest.fail("同步线程不能加载插件"))
    old, new = _provider("first", name), _provider("second", name)
    restored = restore_providers({old["config_id"]: old}, {new["config_id"]: new}, remove_missing=True)
    assert set(restored) == {old["config_id"], new["config_id"]}
    with pytest.raises(RuntimeError, match="本机登录一次"):
        OAuthCache.renewal_key("second", {})
    assert OAuthCache.renewal_key("first", {}) == "first"
