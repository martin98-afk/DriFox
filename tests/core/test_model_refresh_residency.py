"""模型目录刷新时的大缓存与回退语义。"""

import time

import pytest

from plugins.conversation_engine.core.modelmeta import models_dev_sync as sync


def _catalog(stale):
    caps = {"a": {"cost": {"input": 1.0}, "note": "🦊" * 48_000}}
    return {
        "_cached_at": time.time() - (2 * sync.CACHE_TTL_SECONDS if stale else 0),
        "_content_version": sync.CACHE_CONTENT_VERSION,
        "_schema_version": sync.CACHE_SCHEMA_VERSION,
        "provider_models": {"服务商": ["a"]},
        "model_capabilities": caps,
        "model_capabilities_partitioned": {"p": caps},
    }


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("result", [None, ({}, {}, {})])
def test_refresh_failure_restores_same_snapshot(tmp_path, monkeypatch, force, result):
    path = tmp_path / "catalog.json"
    old = _catalog(stale=not force)
    sync._save_cache(old, path)
    calls = []

    def replace():
        calls.append(True)
        sync._save_cache({"provider_models": {"其它服务商": ["b"]}}, path)
        return result, "test"

    monkeypatch.setattr(sync, "_fetch_remote", replace)
    catalog = sync.load_dynamic_models(force=force, cache_path=path)
    assert calls == [True] and catalog.from_cache
    assert catalog.fetched_at == old["_cached_at"]
    assert catalog.provider_models == old["provider_models"]
    assert catalog.model_capabilities == old["model_capabilities"]
    assert catalog.model_capabilities["a"] is catalog.model_capabilities_partitioned["p"]["a"]
    assert sync._load_cache(path) == {"provider_models": {"其它服务商": ["b"]}}


def test_refresh_success_skips_expanding_stale_catalog(tmp_path, monkeypatch):
    path = tmp_path / "catalog.json"
    sync._save_cache(_catalog(stale=True), path)
    monkeypatch.setattr(sync, "_decode_indexed_cache", lambda *_: pytest.fail("不应展开过期模型条目"))
    monkeypatch.setattr(sync, "_fetch_remote", lambda: (({"当前": ["b"]}, {}, {}), "test"))
    catalog = sync.load_dynamic_models(cache_path=path)
    assert catalog.provider_models == {"当前": ["b"]} and not catalog.from_cache


@pytest.mark.parametrize("allow_network", [True, False])
def test_current_catalog_and_offline_force_stay_local(tmp_path, monkeypatch, allow_network):
    path = tmp_path / "catalog.json"
    data = _catalog(stale=not allow_network)
    sync._save_cache(data, path)
    monkeypatch.setattr(sync, "_fetch_remote", lambda: pytest.fail("不应联网"))
    catalog = sync.load_dynamic_models(cache_path=path, force=not allow_network, allow_network=allow_network)
    assert catalog.from_cache and catalog.model_capabilities == data["model_capabilities"]


@pytest.mark.parametrize("timestamp", [10**400, "过期"])
def test_invalid_large_cache_timestamp_allows_online_recovery(tmp_path, monkeypatch, timestamp):
    path = tmp_path / "catalog.json"
    sync._save_cache({**_catalog(stale=False), "_cached_at": timestamp}, path)
    monkeypatch.setattr(sync, "_fetch_remote", lambda: (({"当前": ["b"]}, {}, {}), "test"))
    catalog = sync.load_dynamic_models(cache_path=path)
    assert catalog.provider_models == {"当前": ["b"]} and not catalog.from_cache
