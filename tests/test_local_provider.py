"""本机服务商同步仅允许调用插件自己的回环服务，不覆盖已有手动设置。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.qt_frontend.capabilities.local_provider import _local_profile, _sync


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


def _controller(saved):
    cfg = SimpleNamespace(secrets_locked=False, llm_saved_providers=SimpleNamespace(value=saved), set=Mock())
    window = Mock()
    ctl = SimpleNamespace(cfg=cfg, _all_windows=lambda: [window])
    profiles = SimpleNamespace(
        compute_provider_config_id=lambda info: "demo-id",
        apply_provider_save=lambda data, info, name, is_new: data.update({"demo-id": info}),
    )
    return ctl, profiles, window


def test_local_provider_sync_is_idempotent():
    info = _local_profile("demo", _definition(), [" x ", "x", "y"])
    assert info["API_KEY"] == "" and info["模型列表"] == ["x", "y"]
    ctl, profiles, window = _controller({})
    assert _sync(ctl, profiles, info) == "created"
    assert not ctl.cfg.llm_saved_providers.value
    saved = ctl.cfg.set.call_args.args[1]
    ctl.cfg.llm_saved_providers.value = saved
    assert _sync(ctl, profiles, info) == "unchanged"
    window._load_model_configs.assert_called_once()
    saved["demo-id"] = {**info, "模型名称": "y", "name": "我选的", "temperature": 0.6}
    assert _sync(ctl, profiles, {**info, "模型列表": ["z", "y"]}) == "updated"
    assert ctl.cfg.set.call_args.args[1]["demo-id"] == {**saved["demo-id"], "模型列表": ["z", "y"]}


@pytest.mark.parametrize(
    "profile",
    [
        {"manual": {"provider_name": "demo"}},
        {"demo-id": {"provider_name": "demo", "API_KEY": "manual"}},
        {"demo-id": {"provider_name": "another"}},
    ],
)
def test_local_provider_never_overwrites_or_unlocks(profile):
    info = _local_profile("demo", _definition(), ["x"])
    ctl, profiles, window = _controller(profile)
    assert _sync(ctl, profiles, info) == "manual"
    ctl.cfg.secrets_locked = True
    with pytest.raises(PermissionError):
        _sync(ctl, profiles, info)
    ctl.cfg.set.assert_not_called()
    window._load_model_configs.assert_not_called()
