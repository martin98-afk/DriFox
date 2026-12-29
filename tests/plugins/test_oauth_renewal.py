"""使用隔离目录、虚构令牌和进程间屏障复现同机续期竞争。"""

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from drifox_zero.sdk import OAuthCache
from plugins.foundation.utils import oauth_cache

ROOT = Path(__file__).resolve().parents[2]
PROVIDERS = ROOT / "plugins/system-providers/providers"


def load(name):
    spec = importlib.util.spec_from_file_location(name, PROVIDERS / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))


def test_isolated_directory_does_not_read_login_from_installed_app(tmp_path, monkeypatch):
    monkeypatch.setattr(oauth_cache, "installed_data_dir", lambda: pytest.fail("不应访问真实账户"))
    cache = OAuthCache("openai_codex_oauth")
    cache.put("seed", access_token="isolated")
    assert cache.directory.is_relative_to(tmp_path)
    assert not OAuthCache("anthropic_oauth").get("seed")
    assert not cache.get("other")


def test_development_imports_only_matching_newer_login(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DRIFOX_DATA_DIR")
    installed = tmp_path / "installed"
    monkeypatch.setattr(oauth_cache, "installed_data_dir", lambda: installed)
    dev = OAuthCache("openai_codex_oauth")
    legacy = tmp_path / ".drifox/openai_codex_oauth/cache"
    legacy.mkdir(parents=True)
    file = legacy / dev.path("seed").name
    old = dict(access_token="old", refresh_token="rotated", issued_at=2, account_id="one")
    file.write_bytes(json.dumps(old).encode())
    assert dev.get("different") == {}
    assert dev.get("seed") == old
    monkeypatch.setattr(oauth_cache, "get_app_data_dir", lambda: installed)
    packaged = OAuthCache("openai_codex_oauth")
    assert packaged.get("seed") == old
    packaged.put("seed", access_token="latest", refresh_token="latest-rt", issued_at=3)
    assert dev.get("seed")["refresh_token"] == "latest-rt"
    file.write_bytes(json.dumps(dict(old, issued_at=4, account_id="wrong")).encode())
    assert dev.get("seed")["account_id"] == "one"
    assert dev.get("seed")["access_token"] == "latest"
    if os.name == "posix":
        assert dev.path("seed").stat().st_mode & 0o777 == 0o600


def test_atomic_replace_failure_preserves_previous_generation(monkeypatch):
    cache = OAuthCache("test_oauth")
    cache.put("seed", refresh_token="first")

    def fail(*args):
        raise OSError("no space")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        cache.put("seed", refresh_token="second")
    assert cache.get("seed")["refresh_token"] == "first"
    assert not list(cache.directory.glob(".oauth-*"))


@pytest.mark.parametrize("name", ["openai_codex", "kimi_coding", "xai", "anthropic"])
def test_rotations_follow_the_original_config_across_reload(name, monkeypatch):
    cfg = {"API_KEY": "seed"}
    calls = []

    def exchange(url, **kwargs):
        body = kwargs.get("form_body") or kwargs["json_body"]
        calls.append(body["refresh_token"])
        return 200, {"access_token": f"at{len(calls)}", "refresh_token": f"rt{len(calls)}", "expires_in": 60}

    for cycle in (1, 2):
        mod = load(name + "_oauth")
        oa = mod._shared()
        monkeypatch.setattr(oa, "request_json", exchange)
        oa.cache_put(name, "seed", expires_at=1, account_id="keep")
        assert mod._authorization(cfg) == f"Bearer at{cycle}"
        assert mod._authorization(cfg) == f"Bearer at{cycle}"
        assert mod._force_refresh(cfg)
        assert oa.cache_get(name, "seed")["account_id"] == "keep"
    assert calls == ["seed", "rt1"]
    assert cfg == {"API_KEY": "seed"}


def test_rejection_does_not_repeat_or_disclose_the_response(monkeypatch):
    mod = load("openai_codex_oauth")
    oa = mod._shared()
    cfg = {"API_KEY": "seed"}
    calls = []

    def reject(*args, **kwargs):
        calls.append(1)
        return 401, {"error": {"code": "refresh_token_reused", "message": "secret-value"}}

    monkeypatch.setattr(oa, "request_json", reject)
    oa.cache_put("openai_codex", "seed", refresh_token="rotated", account_id="one")
    with pytest.raises(RuntimeError, match="refresh_token_reused") as failure:
        mod._get_entry(cfg)
    assert "secret-value" not in str(failure.value)
    assert mod._account_id_header(cfg) is None
    assert mod._force_refresh(cfg) is False
    assert calls == [1]
    entry = oa.cache_get("openai_codex", "seed")
    assert entry["refresh_token"] == "rotated"
    assert "secret-value" not in str(entry)


def test_failed_early_refresh_preserves_still_live_access(monkeypatch):
    mod = load("openai_codex_oauth")
    oa = mod._shared()
    cfg = {"API_KEY": "seed"}
    monkeypatch.setattr(oa, "request_json", lambda *a, **k: (503, {}))
    oa.cache_put("openai_codex", "seed", access_token="alive", issued_at=1, expires_at=time.time() + 120)
    assert mod._authorization(cfg) == "Bearer alive"
    assert not mod._force_refresh(cfg)
    oa.cache_put("openai_codex", "seed", expires_at=1)
    assert mod._authorization(cfg) == ""


def test_codebuddy_daily_save_cannot_revert_foreground_refresh():
    mod = load("codebuddy")
    entry = mod._cache_put("seed", "old", uid="one")
    seen = []

    def refresh(key):
        seen.append(key)
        return dict(access_token="new", refresh_token=f"rotated-{len(seen)}")

    auth = SimpleNamespace(refresh=refresh)
    for _ in range(2):
        mod._STORE.put("seed", expires_at=1)
        mod._exchange_access_token("seed", auth=auth)
        entry["daily"] = {"done": True}
        mod._save_entry(entry)
    assert seen == ["seed", "rotated-1"]
    assert mod._cache_get("seed")["rotated_refresh_token"] == "rotated-2"
    assert mod._cache_get("seed")["daily"]["done"]
    assert not mod._cache_path("rotated-1").exists()


def test_copilot_forced_renewal_is_visible_to_both_clients(monkeypatch):
    first, second = load("github_copilot"), load("github_copilot")
    first._STORE.put("gh", copilot_token="old", issued_at=1, expires_at=time.time() + 900)
    auth = SimpleNamespace(fetch_copilot_token=lambda key: {"token": "new"})
    monkeypatch.setattr(first, "_load_auth_module", lambda: auth)
    assert second._exchange_copilot_token("gh") == "old"
    assert first._force_refresh({"API_KEY": "gh"})
    assert second._exchange_copilot_token("gh") == "new"


def test_concurrent_processes_refresh_once(tmp_path):
    script = """
import os, time
from pathlib import Path
from drifox_zero import configure
configure(Path.cwd())
from tests.plugins.test_oauth_renewal import load
mod = load("openai_codex_oauth")
root = Path(os.environ["DRIFOX_DATA_DIR"])
def exchange(url, **kwargs):
    assert kwargs["form_body"]["refresh_token"] == "seed"
    (root / "exchanged").touch(exist_ok=False)
    time.sleep(0.25)
    return 200, dict(access_token="shared", refresh_token="rotated", expires_in=3600)
mod._shared().request_json = exchange
(root / ("waiting-" + str(os.getpid()))).touch()
end = time.monotonic() + 12
while len(list(root.glob("waiting-*"))) < 2:
    assert time.monotonic() < end
    time.sleep(0.01)
assert mod._authorization({"API_KEY":"seed"}) == "Bearer shared"
"""
    children = [subprocess.Popen([sys.executable, "-c", script], cwd=ROOT) for _ in range(2)]
    try:
        assert [p.wait(timeout=25) for p in children] == [0, 0]
    finally:
        for p in children:
            if p.poll() is None:
                p.kill()
                p.wait()
    assert OAuthCache("openai_codex_oauth").get("seed")["refresh_token"] == "rotated"


def test_cloud_import_does_not_consume_original_devices_refresh(monkeypatch):
    from plugins.integrations.sync.repository import restore_providers

    row = {"provider_name": "OpenAI Codex (OAuth)", "API_KEY": "remote", "config_id": "id"}
    assert restore_providers({}, {"id": row})["id"] == row
    mod = load("openai_codex_oauth")
    oa = mod._shared()
    monkeypatch.setattr(oa, "request_json", lambda *a, **k: pytest.fail("不能消费另一台机器的续期凭据"))
    with pytest.raises(RuntimeError, match="本机登录一次"):
        mod._get_entry(row)
    oa.cache_put("openai_codex", "remote", access_token="active", refresh_token="new", expires_at=time.time() + 600)
    assert mod._authorization(row) == "Bearer active"


def test_reused_grant_stays_blocked_until_new_login(monkeypatch):
    mod = load("openai_codex_oauth")
    oa = mod._shared()
    cfg = {"API_KEY": "seed"}
    monkeypatch.setattr(oa, "request_json", lambda *a, **k: (401, {"error": "refresh_token_reused"}))
    assert not mod._force_refresh(cfg)
    assert oa.cache_get("openai_codex", "seed")["refresh_denied"]
    monkeypatch.setattr(oa, "request_json", lambda *a, **k: pytest.fail("不应再次提交已拒绝的令牌"))
    assert not mod._force_refresh(cfg)
    oa.cache_put("openai_codex", "seed", access_token="live", refresh_token="new", expires_at=time.time() + 900)
    assert not oa.cache_get("openai_codex", "seed").get("refresh_denied")
    assert mod._authorization(cfg) == "Bearer live"


def test_terminal_grant_notifies_once_and_keeps_valid_access(monkeypatch):
    mod = load("openai_codex_oauth")
    oa = mod._shared()
    cfg = {"API_KEY": "seed"}
    notices = []
    monkeypatch.setattr(mod, "_notify_desktop", lambda title, body, **kw: notices.append(title) or True)
    monkeypatch.setattr(oa, "request_json", lambda *a, **k: (401, {"error": "refresh_token_reused"}))
    oa.cache_put("openai_codex", "seed", access_token="alive", issued_at=1, expires_at=time.time() + 120)
    assert mod._authorization(cfg) == "Bearer alive"
    assert mod._authorization(cfg) == "Bearer alive"
    oa.cache_put("openai_codex", "seed", expires_at=1)
    assert mod._authorization(cfg) == ""
    assert notices == ["Codex 需要重新授权"]


def test_newer_legacy_access_cannot_reenable_rejected_grant(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DRIFOX_DATA_DIR")
    monkeypatch.setattr(oauth_cache, "installed_data_dir", lambda: tmp_path / "installed")
    dev = OAuthCache("openai_codex_oauth")
    dev.put("seed", refresh_token="reused", refresh_denied=True, issued_at=1)
    legacy = tmp_path / ".drifox/openai_codex_oauth/cache"
    legacy.mkdir(parents=True)
    file = legacy / dev.path("seed").name
    file.write_bytes(json.dumps(dict(access_token="live", issued_at=2)).encode())
    assert dev.get("seed")["refresh_denied"]
    file.write_bytes(json.dumps(dict(access_token="live", refresh_token="reused", issued_at=3)).encode())
    assert dev.get("seed")["refresh_denied"]
    file.write_bytes(json.dumps(dict(access_token="fresh", refresh_token="new", issued_at=4)).encode())
    assert not dev.get("seed").get("refresh_denied")


def _device_login(monkeypatch, replies):
    """走真实 urllib 封装，复现浏览器已打开后第二次轮询代理断开的过程。"""
    from unittest.mock import Mock

    mod = load("openai_codex_oauth")
    oa = mod._shared()
    monkeypatch.setattr(oa, "open_browser", lambda *_: None)
    monkeypatch.setattr(oa, "copy_to_clipboard", lambda *_: True)
    monkeypatch.setattr(oa, "interruptible_sleep", lambda *_: None)
    monkeypatch.setattr(oa, "ssl_context", lambda: None)
    calls = []

    def request(req, **kwargs):
        from contextlib import nullcontext
        from urllib.error import URLError

        calls.append(req.full_url)
        result = replies.pop(0)
        if result == "tunnel":
            raise URLError(OSError("Tunnel connection failed: 503 Service Unavailable"))
        if result == "timeout":
            raise TimeoutError("read timed out")
        status, body = result
        return nullcontext(SimpleNamespace(status=status, read=Mock(return_value=json.dumps(body).encode())))

    monkeypatch.setattr(oa.urllib.request, "urlopen", request)
    return mod, calls


_DEVICE = (200, {"device_auth_id": "id", "user_code": "code", "interval": 1})
_GRANT = (200, {"authorization_code": "ac", "code_verifier": "verifier"})
_TOKENS = (200, {"access_token": "new", "refresh_token": "fresh", "expires_in": 3600})


def test_codex_poll_recovers_from_proxy_503_without_reopening_browser(monkeypatch):
    mod, calls = _device_login(
        monkeypatch, [_DEVICE, (403, {}), "tunnel", (503, {}), (429, {}), _GRANT, "tunnel", _TOKENS]
    )
    oa = mod._shared()
    oa.cache_put("openai_codex", "old", refresh_denied=True)
    result = mod._login()
    assert result["api_key"] == "fresh"
    assert mod._authorization({"API_KEY": "fresh"}) == "Bearer new"
    assert calls == [mod.DEVICE_USER_CODE_URL] + [mod.DEVICE_TOKEN_URL] * 5 + [mod.TOKEN_URL] * 2
    assert oa.cache_get("openai_codex", "old")["refresh_denied"]


def test_codex_poll_has_bounded_outage_and_no_secrets_in_error(monkeypatch):
    mod, calls = _device_login(monkeypatch, [_DEVICE] + ["tunnel"] * 15)
    with pytest.raises(RuntimeError, match="代理.*503") as err:
        mod._login()
    assert 2 < len(calls) <= 10
    assert "auth.openai.com" not in str(err.value)
    assert not list(mod._shared()._cache("openai_codex").directory.glob("*.json"))


def test_codex_exchange_ambiguous_timeout_does_not_replay_authorization_code(monkeypatch):
    mod, calls = _device_login(monkeypatch, [_DEVICE, _GRANT, "timeout", _TOKENS])
    with pytest.raises(RuntimeError):
        mod._login()
    assert calls.count(mod.TOKEN_URL) == 1


def test_codex_poll_retry_cancels_before_another_request(monkeypatch):
    import threading

    mod, calls = _device_login(monkeypatch, [_DEVICE, "tunnel", _GRANT, _TOKENS])
    event = threading.Event()

    def cancel_on_retry(delay, cancel_event):
        if len(calls) == 2:
            event.set()
            assert cancel_event is event
            raise mod._shared().OAuthCancelled()

    monkeypatch.setattr(mod._shared(), "interruptible_sleep", cancel_on_retry)
    with pytest.raises(RuntimeError, match="中止"):
        mod._login(event)
    assert calls == [mod.DEVICE_USER_CODE_URL, mod.DEVICE_TOKEN_URL]


def test_codex_renewal_warning_is_timed_and_does_not_imply_chat_failed(monkeypatch):
    import drifox_zero.sdk as sdk

    mod = load("openai_codex_oauth")
    notices = []
    monkeypatch.setattr(sdk, "caps_for", lambda *a, **k: lambda title, msg, **kw: notices.append((msg, kw)))
    oa = mod._shared()
    oa.cache_put("openai_codex", "old", access_token="active", expires_at=time.time() + 900, refresh_denied=True)
    assert mod._authorization({"API_KEY": "old"}) == "Bearer active"
    assert "仍可" in notices[0][0]
    assert 0 < notices[0][1]["duration"] <= 12000
    oa.cache_put("openai_codex", "fresh", access_token="new", expires_at=time.time() + 900)
    assert mod._authorization({"API_KEY": "fresh"}) == "Bearer new"
    assert len(notices) == 1


@pytest.mark.parametrize(
    ("subject", "account", "denied", "recover"),
    [("one", "ws", True, True), ("two", "ws", True, False), ("one", "other", True, False),
     ("", "ws", True, False), ("one", "ws", False, False)],
)
def test_codex_reconnects_only_same_user_and_workspace_on_save(monkeypatch, subject, account, denied, recover):
    import base64

    mod = load("openai_codex_oauth")
    oa = mod._shared()

    def access(user, workspace, label):
        data = {"sub": user, "iss": mod.AUTH_BASE, "client_id": mod.CLIENT_ID,
                mod.JWT_CLAIM_PATH: {"chatgpt_account_id": workspace}}
        return label + "." + base64.urlsafe_b64encode(json.dumps(data).encode()).decode() + ".sig"

    old = access("one", "ws", "old")
    new = access(subject, account, "new")
    store = OAuthCache("openai_codex_oauth")
    store.put("seed", access_token=old, refresh_token="denied", account_id="ws", refresh_denied=denied, issued_at=1)
    store.put("draft", access_token=new, refresh_token="draft", account_id=account, expires_at=time.time() + 3600)
    assert mod._recover_login("seed", "draft") is recover
    if not recover:
        assert store.get("seed")["access_token"] == old
        assert store.get("draft")["access_token"] == new
        return
    assert not store.get("seed").get("refresh_denied")
    assert not store.get("draft").get("refresh_token")
    another = load("openai_codex_oauth")
    assert another._authorization({"API_KEY": "seed"}) == "Bearer " + new
    store.put("seed", expires_at=1)
    calls = []

    def exchange(url, **kw):
        calls.append(kw["form_body"]["refresh_token"])
        return 200, {"access_token": "rotated", "refresh_token": "successor"}

    monkeypatch.setattr(another._shared(), "request_json", exchange)
    assert another._authorization({"API_KEY": "seed"}) == "Bearer rotated"
    assert mod._authorization({"API_KEY": "seed"}) == "Bearer rotated"
    assert calls == ["draft"]
