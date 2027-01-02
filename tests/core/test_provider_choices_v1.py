"""Provider choices are detached, JSON-only and never wait for plugin loading."""

import json

from plugins.model_backend.registries.provider_registry import ProviderDef, ProviderRegistry
from plugins.qt_frontend.dependencies import editor_settings


def test_cold_choices_and_ready_event(monkeypatch):
    registry = ProviderRegistry()
    monkeypatch.setattr(ProviderRegistry, "get_instance", lambda: registry)
    monkeypatch.setattr(registry, "ensure_loaded", lambda: (_ for _ in ()).throw(AssertionError("blocking")))
    for name, kind in (("z", "chat"), ("a", "new_kind"), ("b", "new_kind")):
        registry.register(ProviderDef(name=name, api_url="https://invalid/?key=private", capability_type=kind))
    choices = editor_settings.provider_choices_v1()
    assert json.loads(json.dumps(choices)) == {
        "version": 1, "ready": False, "names": ["a", "b", "z"], "capabilities": ["chat", "new_kind"]
    }
    choices["names"].clear()
    assert editor_settings.provider_choices_v1()["names"] == ["a", "b", "z"]
    events = []
    editor_settings.on_providers_ready_v1(events.append)
    registry._fire_ready()
    registry._fire_ready()
    assert events == [{"version": 1, "event": "providers.ready"}]
