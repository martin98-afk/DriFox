"""本机服务商同步仅允许调用插件自己的回环服务，不覆盖已有手动设置。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.model_backend.core.modelmeta import local_provider
from plugins.model_backend.core.modelmeta.local_provider import local_profile as _local_profile


def _definition(**values):
    params = dict(
        name="demo",
        source="plugin:demo",
        auth_type="bearer",
        api_url="http://127.0.0.1:3425/v1",
        capability_type="chat",
    )
    return SimpleNamespace(**{**params, **values})


@pytest.mark.parametrize(
    "changes",
    [
        {"source": "plugin:other"},
        {"capability_type": "audio"},
        {"api_url": "https://example.com/v1"},
        {"api_url": "http://127.0.0.1/v1"},
        {"api_url": "http://user@127.0.0.1:8080/v1"},
        {"api_url": "http://127.0.0.1:8080/path?key=1"},
    ],
)
def test_local_provider_boundary(changes):
    with pytest.raises((ValueError, PermissionError)):
        _local_profile("demo", _definition(**changes), ["test"])


@pytest.mark.parametrize("models", [[], "one", [None], ["  "], ["a\nb"], ["x" * 513]])
def test_local_provider_rejects_bad_names(models):
    with pytest.raises(ValueError):
        _local_profile("demo", _definition(), models)


def _controller(saved, monkeypatch):
    cfg = SimpleNamespace(secrets_locked=False, llm_saved_providers=SimpleNamespace(value=saved), set=Mock())
    window = Mock()
    ctl = SimpleNamespace(cfg=cfg, _all_windows=lambda: [window])
    profiles = SimpleNamespace(
        compute_provider_config_id=lambda info: "demo-id",
        apply_provider_save=lambda data, info, name, is_new: data.update({"demo-id": info}),
    )
    monkeypatch.setattr(local_provider, "provider_profile", profiles)
    return ctl, window


def test_local_provider_sync_is_idempotent(monkeypatch):
    info = _local_profile("demo", _definition(), [" x ", "x", "y"])
    assert info["API_KEY"] == "" and info["模型列表"] == ["x", "y"]
    ctl, window = _controller({}, monkeypatch)
    assert local_provider.sync_profile(ctl.cfg, info) == "created"
    assert not ctl.cfg.llm_saved_providers.value
    saved = ctl.cfg.set.call_args.args[1]
    ctl.cfg.llm_saved_providers.value = saved
    assert local_provider.sync_profile(ctl.cfg, info) == "unchanged"
    window._load_model_configs.assert_not_called()
    saved["demo-id"] = {**info, "模型名称": "y", "name": "我选的", "temperature": 0.6}
    assert local_provider.sync_profile(ctl.cfg, {**info, "模型列表": ["z", "y"]}) == "updated"
    assert ctl.cfg.set.call_args.args[1]["demo-id"] == {**saved["demo-id"], "模型列表": ["z", "y"]}


@pytest.mark.parametrize(
    "profile",
    [
        {"manual": {"provider_name": "demo"}},
        {"demo-id": {"provider_name": "demo", "API_KEY": "manual"}},
        {"demo-id": {"provider_name": "another"}},
    ],
)
def test_local_provider_never_overwrites_or_unlocks(profile, monkeypatch):
    info = _local_profile("demo", _definition(), ["x"])
    ctl, window = _controller(profile, monkeypatch)
    assert local_provider.sync_profile(ctl.cfg, info) == "manual"
    ctl.cfg.secrets_locked = True
    with pytest.raises(PermissionError):
        local_provider.sync_profile(ctl.cfg, info)
    ctl.cfg.set.assert_not_called()
    window._load_model_configs.assert_not_called()


def test_local_provider_ui_only_refreshes_on_changed_status(monkeypatch):
    from plugins.qt_frontend.capabilities.local_provider import connect_local
    from plugins.qt_frontend import dependencies
    from plugins.qt_frontend.widgets.cards import global_card_controller

    controller, window = SimpleNamespace(), Mock()
    controller._all_windows = lambda: [window]
    command = Mock(side_effect=["created", "unchanged", "updated", "manual"])
    monkeypatch.setattr(dependencies, "editor_settings", SimpleNamespace(sync_local_provider=command))
    monkeypatch.setattr(global_card_controller, "get_global_card_controller", lambda: controller)
    access = Mock()
    scoped = connect_local(None, SimpleNamespace(plugin="demo", check_access=access))
    assert [scoped("demo", ["model"]) for _ in range(4)] == ["created", "unchanged", "updated", "manual"]
    assert window._load_model_configs.call_count == 2
    assert access.call_count == 4
    command.assert_called_with("demo", "demo", ["model"])


def test_connection_checks_access_before_backend(monkeypatch, qapp):
    from plugins.qt_frontend import dependencies
    from plugins.qt_frontend.capabilities.local_provider import connect_local
    from plugins.qt_frontend.widgets.cards import global_card_controller

    window = Mock()
    ctl = SimpleNamespace(_all_windows=lambda: [window])
    monkeypatch.setattr(global_card_controller, "get_global_card_controller", lambda: ctl)
    backend = Mock(return_value="created")
    monkeypatch.setattr(dependencies, "editor_settings", SimpleNamespace(sync_local_provider=backend))
    ctx = SimpleNamespace(plugin="demo", check_access=Mock(side_effect=PermissionError))
    sync = connect_local(None, ctx)
    with pytest.raises(PermissionError):
        sync("demo", ["synthetic"])
    backend.assert_not_called()
    window._load_model_configs.assert_not_called()
    ctx.check_access.side_effect = None
    assert sync("demo", ["synthetic"]) == "created"
    backend.assert_called_once_with("demo", "demo", ["synthetic"])
    window._load_model_configs.assert_called_once_with()
