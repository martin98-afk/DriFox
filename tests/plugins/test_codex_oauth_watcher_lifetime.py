"""桌面服务商热更新、试载失败及临时注册表退出都要唤醒旧的公告轮询。"""

import gc
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from drifox_zero import sdk
from plugins.model_backend.registries.provider_registry import ProviderRegistry
from tests.plugins.test_codex_oauth_reset_notify import _load
from tests.plugins.test_provider_entry_lifetime import env as provider_env
from tools.eol_guard import write_text_keep_eol

_SOURCE = Path(__file__).resolve().parents[2] / "plugins/system-providers/providers/openai_codex_oauth.py"
_NAME = "OpenAI Codex (OAuth)"


@pytest.fixture
def workers(monkeypatch):
    monkeypatch.delenv("DRIFOX_NO_CODEX_RESET_FEED", raising=False)
    spawned = []
    start = threading.Thread.start

    def track(thread):
        if thread.name == "codex-tibo-reset-watch":
            spawned.append(thread)
        return start(thread)

    monkeypatch.setattr(threading.Thread, "start", track)
    monkeypatch.setattr(sdk, "frontend_attached", lambda: True)
    return spawned


def _stopped(thread):
    thread.join(timeout=3)
    assert not thread.is_alive()


def test_reload_and_failed_trial_retire_only_the_previous_watcher(provider_env, workers):
    folder, svc, watcher, reg, *_ = provider_env
    path = folder / "a.py"
    source = _SOURCE.read_text("utf-8") + "\n_check_tibo_reset = lambda: None\n"
    write_text_keep_eol(path, source)
    assert svc._do_single_reload("entry-lifetime", "providers")["providers"]
    first = reg.get(_NAME)
    assert first is not None
    (original,) = workers
    assert original.is_alive()

    invalid = (
        source + "\nload = register\ndef register(registry):\n    load(registry)\n    raise RuntimeError('trial')\n"
    )
    write_text_keep_eol(path, invalid)
    assert not watcher.reload_plugin("entry-lifetime")
    assert reg.get(_NAME) is first and original.is_alive()
    for trial in workers[1:]:
        _stopped(trial)

    write_text_keep_eol(path, source + "\n# 第二代\n")
    assert watcher.reload_plugin("entry-lifetime")
    new = reg.get(_NAME)
    assert new is not None and new is not first
    _stopped(original)
    assert workers[-1].is_alive()
    watcher.unload_plugin("entry-lifetime")
    _stopped(workers[-1])
    # 即使 UI 仍持有两代定义，也不能让过期的调用重新启动轮询。
    for provider in (first, new):
        provider.coding_plan_fetcher.__globals__["_start_tibo_watcher"]()
    assert not any(worker.is_alive() for worker in workers)


def test_late_attach_single_worker_and_abandoned_registry(monkeypatch, workers):
    mod = _load()
    monkeypatch.setattr(mod, "_check_tibo_reset", lambda: None)
    cleanups = []
    monkeypatch.setattr(sdk, "pool_for", lambda **_: SimpleNamespace(on_dispose=cleanups.append))
    reg = ProviderRegistry()
    with monkeypatch.context() as patch:
        patch.setattr(sdk, "frontend_attached", lambda: False)
        mod.register(reg)
    assert not workers
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: mod._start_tibo_watcher(), range(32)))
    (worker,) = workers
    assert len(cleanups) == 1 and worker.is_alive()
    del reg
    gc.collect()
    _stopped(worker)
    cleanups[0]()


def test_rejected_definition_does_not_start_watcher(monkeypatch, workers):
    mod = _load()
    monkeypatch.setattr(mod, "_check_tibo_reset", lambda: None)
    monkeypatch.setattr(sdk, "pool_for", lambda **_: pytest.fail("拒绝注册时不应构造能力池"))
    mod.register(SimpleNamespace(register=lambda _provider: False))
    assert not workers


def test_disposal_during_request_cannot_publish_stale_results(monkeypatch):
    monkeypatch.delenv("DRIFOX_NO_CODEX_RESET_FEED", raising=False)
    mod = _load()

    def reply(*args, **kwargs):
        mod._tibo_stop.set()
        return 200, {"tweets": [{"id": "stale", "kind": "signal"}]}

    monkeypatch.setattr(mod, "_tibo_acquire_check_slot", lambda: True)
    monkeypatch.setattr(mod, "_shared", lambda: SimpleNamespace(request_json=reply))
    monkeypatch.setattr(mod, "_tibo_state_path", lambda: pytest.fail("过期响应不应访问公告状态"))
    monkeypatch.setattr(mod, "_notify_desktop", lambda *_: pytest.fail("过期响应不应通知桌面"))
    mod._check_tibo_reset()
