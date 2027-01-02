"""Qt host policy and lifecycle regression tests (no native login changes)."""

import ast
import json
from pathlib import Path
from threading import Event, get_ident

import pytest

from plugins.foundation.utils import desktop_process
from plugins.qt_frontend.dependencies import base_paths, desktop_process as host


def test_restart_normalizes_only_requested_mode_and_drops_helpers():
    flags = ["--safe-mode", "--keep", "--safe-mode", "--configure-auto-start=on"]
    extra = ["--startup-error-file=secret", "--safe-mode"]
    assert host.restart_arguments_v1(flags, "normal", extra=extra)["arguments"] == ["--keep"]
    assert host.restart_arguments_v1(flags, "safe", extra=extra) == {
        "version": 1, "arguments": ["--keep", "--safe-mode"]
    }
    with pytest.raises(ValueError):
        host.restart_arguments_v1([], "unknown")
    assert set(host.startup_mode_v1()) == {"version", "mode"}


def test_workspace_draft_and_settings_isolation(monkeypatch, tmp_path):
    draft = base_paths.project_draft_v1
    assert draft(" A ", "", ["a"], [], [], False)["error"] == "duplicate"
    assert draft(" A ", "a", ["a"], [], [], False)["can_submit"]
    assert draft("../escape", "", [], [], [], False)["error"] == "invalid_name"
    assert not draft("a", "a", [], ["x"], ["x"], True)["can_submit"]
    assert draft("a", "a", [], ["y"], ["x"], True)["can_submit"]
    monkeypatch.setenv("DRIFOX_DATA_DIR", str(tmp_path))
    assert host.save_workspace_preference_v1("")["status"] == "isolated"
    monkeypatch.delenv("DRIFOX_DATA_DIR")
    with pytest.raises(ValueError):
        host.save_workspace_preference_v1("../outside")


def test_login_confirmation_is_async_single_flight_and_owner_delivered(qtbot, monkeypatch):
    from plugins.foundation.utils.config import Settings

    cfg = Settings.get_instance()
    owner = get_ident()
    started, release = Event(), Event()
    workers, events = [], []
    enabled = not cfg.auto_start.value

    def confirm(value):
        workers.append(get_ident())
        started.set()
        release.wait(5)
        return False

    monkeypatch.setattr(desktop_process, "apply_login_startup_preference", confirm)
    with pytest.raises(ValueError):
        host.request_login_startup_v1("true", events.append)
    try:
        response = host.request_login_startup_v1(enabled, lambda event: events.append((get_ident(), event)))
        assert response["status"] == "pending"
        qtbot.waitUntil(started.is_set)
        assert host.request_login_startup_v1(enabled, events.append)["status"] == "busy"
        assert not events and workers[0] != owner
    finally:
        release.set()
    qtbot.waitUntil(lambda: bool(events))
    assert events == [(owner, {"version": 1, "status": "cancelled", "enabled": not enabled, "message": ""})]
    assert cfg.auto_start.value != enabled
    with pytest.raises((AttributeError, LookupError, ValueError, PermissionError)):
        host.apply_login_startup_preference(enabled)


def test_local_host_retains_presentation_only_at_migrated_sites():
    root = Path(__file__).resolve().parents[2] / "plugins/qt_frontend"
    manifest = json.loads((root / ".drifox-plugin/plugin.json").read_bytes())
    grants = set(manifest["capabilities"])
    assert "service.foundation:safe_mode" not in grants
    assert {"service.foundation:dispatch", "service.foundation:scene_pixmap_cache"} <= grants
    for name in ("tray_manager.py", "widgets/first_run_guide.py", "utils/app_restart.py",
                 "widgets/new_project_dialog.py", "widgets/cards/settings/llm_settings_card.py"):
        tree = ast.parse((root / name).read_bytes())
        attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        assert not attributes.intersection({
            "SAFE_MODE_FLAG", "apply_login_startup_preference", "get_default_workspaces_dir",
            "request_auto_start_update", "get_registered_command",
        }), name
        if name.endswith("new_project_dialog.py"):
            assert "project_draft_v1" in attributes and "casefold" not in attributes
        if name.endswith("app_restart.py"):
            assert {"restart_arguments_v1", "restart_render_env"} <= attributes
