"""配置镜像按键复制变更，失效的旧连接不能清掉新连接。"""

from types import SimpleNamespace

from plugins.foundation.utils import preferences
from plugins.foundation.utils.config_items import ConfigItem


def _items():
    selected = ConfigItem("LLM", "SelectedModel", "one")
    providers = ConfigItem("LLM", "SavedProviders", [{"models": ["one", "two"]}])
    return selected, providers


def test_model_change_skips_unchanged_catalog_and_keeps_stable_snapshots(monkeypatch):
    selected, providers = _items()
    settings = SimpleNamespace(_items=lambda: [selected, providers], _suppress_save_reason="")
    sent = []
    owner = settings._owner = preferences._Owner(settings, lambda *args: sent.append(args))
    copied = []
    clone = preferences.deepcopy

    def track(value):
        copied.append(value)
        return clone(value)

    monkeypatch.setattr(preferences, "deepcopy", track)
    selected.value = "two"
    assert sent == [(1, {selected.key: "two"})]
    assert copied == ["two"]
    providers.value[0]["models"].append("three")
    owner.publish()
    providers.value[0]["models"].clear()
    assert sent[-1] == (2, {providers.key: [{"models": ["one", "two", "three"]}]})
    owner.publish()
    assert sent[-1] == (3, {providers.key: [{"models": []}]})


def test_save_only_copies_initialized_changed_keys(monkeypatch):
    selected, providers = _items()
    replica = preferences._Replica(SimpleNamespace(_items=lambda: [selected, providers]))
    replica.revisions = {selected.key: 10}
    replica.base = {selected.key: "one"}
    committed = []
    replica.remote = {"commit": lambda patch: committed.append(patch) or (11, {})}
    monkeypatch.setattr(replica, "apply", lambda *args, **kwargs: None)
    copied = []
    monkeypatch.setattr(preferences, "deepcopy", lambda value: copied.append(value) or value)
    replica.save()
    assert not committed and not copied
    selected.value = "two"
    replica.save()
    assert committed == [{selected.key: (10, "two")}]
    assert copied == ["two"]


def test_reconnected_owner_survives_old_notification_failure():
    selected, providers = _items()
    settings = SimpleNamespace(_items=lambda: [selected, providers], _suppress_save_reason="")
    replacement = object()

    def reconnect(*args):
        settings._owner = replacement
        raise ConnectionError

    settings._owner = preferences._Owner(settings, reconnect)
    selected.value = "two"
    assert settings._owner is replacement
