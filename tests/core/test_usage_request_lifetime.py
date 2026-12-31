"""用量和余额的后台结果仅属于发起请求时的配置。"""

from types import SimpleNamespace

import pytest

from plugins.foundation.infra import usage_service as usage


@pytest.fixture(params=["plan", "balance"])
def probe(monkeypatch, request):
    pending, results = [], []

    def schedule(*, target, **_):
        return SimpleNamespace(start=lambda: pending.append(target))

    monkeypatch.setattr(usage, "threading", SimpleNamespace(Thread=schedule))
    svc = usage.UsageService()
    registry = SimpleNamespace(has_balance_support=lambda name: name == "p")
    providers = SimpleNamespace(ProviderRegistry=SimpleNamespace(get_instance=lambda: registry))
    monkeypatch.setattr(usage, "provider_registry", providers)
    monkeypatch.setattr(svc, "_resolve_fetcher", lambda name: dict if name == "p" else None)
    monkeypatch.setattr(svc, "_fetch_balance_sync", lambda name, config: dict(config))
    if request.param == "plan":
        fetch, signal = svc.request_coding_plan, svc.coding_plan_ready
        cache, keys = svc._plan_cache, svc._active_plan_keys
    else:
        fetch, signal = svc.request_balance, svc.balance_ready
        cache, keys = svc._balance_cache, svc._active_balance_keys
    signal.connect(lambda *args: results.append(args))
    yield svc, fetch, pending, results, cache, keys
    if svc._poll_timer:
        svc._poll_timer.stop()


def test_replacement_does_not_wait_for_or_accept_old_result(probe):
    svc, fetch, pending, results, cache, _ = probe
    fetch("p", "id", {"value": "old"})
    svc.invalidate("id")
    fetch("p", "id", {"value": "new"})
    assert len(pending) == 2
    pending[1]()
    pending[0]()
    assert results == [("p", "id", {"value": "new"})]
    assert cache["p", "id"][1] == {"value": "new"}


def test_closed_window_cannot_restart_polling(probe):
    svc, fetch, pending, results, cache, keys = probe
    fetch("p", "id", {})
    svc.unregister("id")
    pending.pop()()
    assert not results
    assert not cache and not keys
    assert not svc._poll_timer.active


def test_slow_initial_request_can_outlast_first_tick(probe):
    svc, fetch, pending, results, _, _ = probe
    config = {"value": "original"}
    fetch("p", "id", config)
    config["value"] = "modified"
    svc._poll_timer.stop()
    svc._on_poll_tick()
    assert svc._poll_timer.active
    assert len(pending) == 1
    pending.pop()()
    assert results == [("p", "id", {"value": "original"})]


def test_unsupported_provider_keeps_no_configuration(probe):
    svc, fetch, pending, results, _, _ = probe
    fetch("unsupported", "id", {"value": "unused"})
    assert results == [("unsupported", "id", None)]
    assert not svc._configs and not pending


def test_ui_queue_cannot_deliver_a_completed_request_after_invalidation(probe, monkeypatch):
    svc, fetch, pending, results, _, _ = probe
    queued = []
    fetch("p", "id", {"value": "old"})
    with monkeypatch.context() as worker:
        worker.setattr(usage.dispatch, "is_owner_thread", lambda: False)
        worker.setattr(usage.dispatch, "post", queued.append)
        pending.pop()()
    assert len(queued) == 1
    svc.invalidate("id")
    fetch("p", "id", {"value": "new"})
    pending.pop()()
    queued.pop()()
    assert results == [("p", "id", {"value": "new"})]


def test_ui_queue_posts_one_broadcast_for_multiple_windows(probe, monkeypatch):
    svc, fetch, pending, results, cache, _ = probe
    queued, second = [], []
    signal = svc.coding_plan_ready if cache is svc._plan_cache else svc.balance_ready
    signal.connect(lambda *args: second.append(args))
    fetch("p", "id", {"value": "current"})
    with monkeypatch.context() as worker:
        worker.setattr(usage.dispatch, "is_owner_thread", lambda: False)
        worker.setattr(usage.dispatch, "post", queued.append)
        pending.pop()()
    assert len(queued) == 1
    assert not results and not second
    queued.pop()()
    assert results == second == [("p", "id", {"value": "current"})]
    fetch("p", "id", {"value": "refreshed"}, force=True)
    assert len(pending) == 1
