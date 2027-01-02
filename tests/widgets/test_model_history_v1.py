"""History and explicit user actions must not share session fallback policy."""

import json
from types import SimpleNamespace

from plugins.qt_frontend.widgets.conversation import model_selection_mixin as ui


def test_history_does_not_inherit_other_session_or_window(monkeypatch):
    cfg = {"provider_name": "demo", "模型列表": ["m"], "API_KEY": "private"}
    messages = [{"role": "assistant", "model_name": "m", "content": "private"}]
    session = SimpleNamespace(
        metadata={"model": {"model_name": "m", "config_id": "b", "extra": "private"}},
        messages=messages,
    )
    host = SimpleNamespace(
        session_manager=SimpleNamespace(get_current_session=lambda: session),
        _valid_configs={"a": cfg, "b": cfg}, _current_provider_name="a", _current_model_name="m",
    )
    original = ui.model_selection.message_target_v1

    def query(*args, **kwargs):
        assert "private" not in json.dumps([args, kwargs])
        return original(*args, **kwargs)

    monkeypatch.setattr(ui, "model_selection", SimpleNamespace(message_target_v1=query))
    resolve = ui.ModelSelectionMixin._message_target
    assert resolve(host, list(messages)) == {"version": 1, "state": "unresolved"}
    assert resolve(host, messages)["config_id"] == "b"
    session.metadata.clear()
    assert resolve(host, messages)["state"] == "unresolved"
    assert resolve(host, clicked={"model_name": "m"})["config_id"] == "a"


def test_precise_target_needs_no_session_read():
    host = SimpleNamespace(
        session_manager=SimpleNamespace(get_current_session=lambda: (_ for _ in ()).throw(AssertionError())),
        _valid_configs={"a": {"provider_name": "demo", "模型列表": ["m"]}},
    )
    resolve = ui.ModelSelectionMixin._message_target
    assert resolve(host, clicked={"model_name": "m", "config_id": "a"})["config_id"] == "a"
    assert resolve(host, [{"role": "assistant", "model_name": "m"}])["config_id"] == "a"


def test_restore_beyond_short_tail():
    host = SimpleNamespace(_valid_configs={"a": {"provider_name": "demo", "模型列表": ["m"]}})
    rows = [{"role": "assistant", "model_name": "m"}] + [{"role": "tool", "model_name": "decoy"}] * 12
    assert ui.ModelSelectionMixin._message_target(host, rows)["config_id"] == "a"
