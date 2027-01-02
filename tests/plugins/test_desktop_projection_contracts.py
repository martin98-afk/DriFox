"""Synthetic preferences, history snapshots and terminal confirmation. No child processes."""

from unittest.mock import Mock

import pytest


def test_stamp_missing_history(monkeypatch):
    from plugins.foundation.infra import message_identity as identity
    from plugins.qt_frontend.dependencies import identities

    resolve = Mock(return_value=identity.MessageIdentity(name="current"))
    monkeypatch.setattr(identity, "resolve_identity", resolve)
    messages = [
        {"role": "assistant", "_identity": {"name": "saved"}},
        {"role": "assistant"}, {"role": "assistant"},
        {"role": "user", "_hook_event": "TeamMail", "content": "来自 [local@win_01]"},
        {"role": "tool"}, None,
    ]
    identities.stamp_missing(messages, session_id="s", team_agent="a", window_id="w")
    resolve.assert_called_once_with("assistant", session_id="s", team_agent="a", window_id="w")
    assert messages[0]["_identity"]["name"] == "saved"
    assert messages[1]["_identity"]["name"] == "current"
    assert messages[1]["_identity"] is not messages[2]["_identity"]
    assert messages[3]["_identity"] == {"name": "local"}
    assert "_identity" not in messages[4]


def test_confirmation_matches_launch(monkeypatch):
    from plugins.foundation.utils import terminal_launcher as launcher
    from plugins.qt_frontend.dependencies import terminal_launcher

    launch = Mock()
    monkeypatch.setattr(launcher, "launch_in_terminal", launch)
    monkeypatch.setattr(launcher.shutil, "which", lambda name: name == "uv")
    confirm = Mock(return_value=False)
    assert not terminal_launcher.confirm_install("pip install synthetic", confirm)
    confirm.assert_called_once_with("uv pip install synthetic")
    with pytest.raises(ValueError):
        terminal_launcher.confirm_install("pip install synthetic\nother", confirm)
    launch.assert_not_called()
    confirm.return_value = True
    assert terminal_launcher.confirm_install("pip install synthetic", confirm)
    launch.assert_called_once_with(confirm.call_args.args[0])


def test_no_lazy_config_or_client_construction(monkeypatch):
    from plugins.foundation.utils import config
    from plugins.qt_frontend.dependencies import base_configuration, sdk_preload

    monkeypatch.setattr(config.Settings, "_instance", None)
    assert not base_configuration.motion_override()
    assert config.Settings._instance is None
    assert not hasattr(base_configuration, "Settings")
    assert not hasattr(sdk_preload, "build_openai_client")
