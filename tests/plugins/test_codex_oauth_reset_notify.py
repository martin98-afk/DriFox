# -*- coding: utf-8 -*-
"""OpenAI Codex (OAuth) 插件内 Tibo 不定时重置公告提醒。

数据源 codex-reset.com/api/feed 的 tweets：signal/candidate 才提示。
首次（无状态文件）播种已有公告不补弹；新公告弹一次；发送失败下轮重试。
"""

import importlib.util
import json
from pathlib import Path

import pytest

_PROVIDERS_DIR = (
    Path(__file__).resolve().parents[2]
    / "plugins"
    / "system-providers"
    / "providers"
)


def _load():
    path = _PROVIDERS_DIR / "openai_codex_oauth.py"
    spec = importlib.util.spec_from_file_location("_test_codex_reset_notify", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeFeed:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def request_json(self, url, *, method, headers, timeout, allow_error):
        assert method == "GET" and timeout == 10.0 and allow_error
        assert set(headers) == {"Accept", "User-Agent"}
        self.calls.append((url, headers))
        if self.payload is None:
            return 0, None
        return 200, self.payload


def _tweet(tid, kind, text="Reset lands before 1pm PST today", at="2026-12-26T03:39:00Z"):
    return {"id": tid, "kind": kind, "at": at, "text": text}


@pytest.fixture()
def env(monkeypatch, tmp_path):
    # Explicitly exercise only the stubbed feed.
    monkeypatch.delenv("DRIFOX_NO_CODEX_RESET_FEED", raising=False)
    mod = _load()
    sent = []
    monkeypatch.setattr(mod, "_notify_desktop", lambda title, message: sent.append((title, message)) or True)
    state_file = tmp_path / "state.json"
    lock_file = tmp_path / "feed.lock"
    monkeypatch.setattr(mod, "_tibo_state_path", lambda: state_file)
    monkeypatch.setattr(mod, "_tibo_lock_path", lambda: lock_file)
    fake = _FakeFeed({"tweets": [_tweet("1", "signal")]})
    monkeypatch.setattr(mod, "_shared", lambda: fake)
    mod._test_sent = sent
    mod._test_fake = fake
    mod._test_state_file = state_file
    mod._test_lock_file = lock_file
    return mod


def test_first_run_seeds_without_notifying(env):
    env._check_tibo_reset()
    assert env._test_sent == []
    data = json.loads(env._test_state_file.read_text(encoding="utf-8"))
    assert data["seen"] == ["1"]


def test_new_announcement_notifies_once(env):
    env._test_state_file.write_text(json.dumps({"seen": ["1"]}), encoding="utf-8")
    env._test_fake.payload = {
        "tweets": [
            _tweet("1", "signal"),
            _tweet("2", "signal", text="Reset lands before 1pm PST today"),
            _tweet("3", "candidate", text="Fun fact: 3X usage this week"),
            _tweet("4", "limits", text="chatter"),
        ]
    }
    env._check_tibo_reset()
    assert len(env._test_sent) == 2
    titles = [t for t, _ in env._test_sent]
    assert titles == ["Codex 重置公告", "Codex 重置动态"]
    _, msg = env._test_sent[0]
    assert "Reset lands before 1pm PST today" in msg
    data = json.loads(env._test_state_file.read_text(encoding="utf-8"))
    assert set(data["seen"]) == {"1", "2", "3"}

    # 再次检查（删锁文件解除节流）：不重复弹
    env._test_lock_file.unlink()
    env._check_tibo_reset()
    assert len(env._test_sent) == 2


def test_notify_failure_retries_next_round(env, monkeypatch):
    env._test_state_file.write_text(json.dumps({"seen": ["1"]}), encoding="utf-8")
    env._test_fake.payload = {"tweets": [_tweet("9", "signal")]}
    outcomes = iter([False, True])
    sent = []
    monkeypatch.setattr(env, "_notify_desktop", lambda title, message: sent.append(title) or next(outcomes))

    env._check_tibo_reset()
    assert sent == ["Codex 重置公告"]
    data = json.loads(env._test_state_file.read_text(encoding="utf-8"))
    assert "9" not in data["seen"]

    env._test_lock_file.unlink()
    env._check_tibo_reset()
    assert sent == ["Codex 重置公告", "Codex 重置公告"]
    data = json.loads(env._test_state_file.read_text(encoding="utf-8"))
    assert "9" in data["seen"]


def test_network_failure_is_silent(env):
    env._test_fake.payload = None
    env._check_tibo_reset()  # 不抛
    assert env._test_sent == []


def test_feed_throttled_between_calls(env):
    env._check_tibo_reset()
    env._check_tibo_reset()
    assert len(env._test_fake.calls) == 1
    # 锁过期（删除锁文件）后下一轮可再查
    env._test_lock_file.unlink()
    env._check_tibo_reset()
    assert len(env._test_fake.calls) == 2


def test_notify_goes_through_capability_pool(monkeypatch):
    """通知走能力池 ui.notify（不直接导入宿主模块）。"""
    import drifox_zero.sdk as sdk

    calls = []

    def fake_caps_for(cap_id, plugin="", surface=""):
        assert cap_id == "ui.notify"
        assert plugin == "system-providers"
        assert surface == "ui"
        return lambda title, message, **kw: calls.append((title, message, kw))

    monkeypatch.setattr(sdk, "caps_for", fake_caps_for)
    mod = _load()
    ok = mod._notify_desktop("Codex 重置公告", "12/26 03:39 · test")
    assert ok is True
    assert len(calls) == 1
    assert calls[0][2].get("kind") == "info"
    assert calls[0][2].get("duration") == 0  # 不自动关闭，只能手动关


def test_notify_degrades_when_capability_unavailable(monkeypatch):
    import drifox_zero.sdk as sdk

    monkeypatch.setattr(sdk, "caps_for", lambda *a, **k: None)
    mod = _load()
    assert mod._notify_desktop("Codex 重置公告", "x") is False


def test_feed_network_error_uses_original_client(env, monkeypatch):
    def unavailable(*args, **kwargs):
        raise RuntimeError("connection failed")

    def original(url, *, headers):
        assert url == env._TIBO_FEED_URL and set(headers) == {"Accept", "User-Agent"}
        return 200, env._test_fake.payload

    monkeypatch.setattr(env._test_fake, "request_json", unavailable)
    monkeypatch.setattr(env._test_fake, "http_json", original, raising=False)
    monkeypatch.setattr(env, "_usage", lambda: env._test_fake)
    env._check_tibo_reset()
    assert json.loads(env._test_state_file.read_text(encoding="utf-8"))["seen"] == ["1"]


def test_general_offline_tests_do_not_start_or_fetch_feed(monkeypatch):
    monkeypatch.setenv("DRIFOX_NO_CODEX_RESET_FEED", "1")
    mod = _load()
    monkeypatch.setattr(mod, "_tibo_acquire_check_slot", lambda: pytest.fail("offline feed lock"))
    monkeypatch.setattr(mod, "_shared", lambda: pytest.fail("offline feed request"))
    mod._start_tibo_watcher()
    mod._check_tibo_reset()
    assert not mod._tibo_watcher_started
