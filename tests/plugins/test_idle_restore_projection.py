from threading import RLock
from types import SimpleNamespace
from unittest.mock import Mock

from plugins.session_backend.services.clients import Client


def test_idle_restore_receipt_preserves_error_and_owner_scope():
    backend = SimpleNamespace(
        _ui_session_id="target", session_snapshot=lambda sid: {
            "running": False, "queued": 0, "seq": 3, "activity": {"state": "error", "error": "test timeout"},
        }, history_manager=None, owns_session=lambda sid: True,
        _is_session_pinned=Mock(return_value=False), _interject_lock=RLock(),
        _recovered_interjects=[{"_delivery_session_id": "other"}],
    )
    client = SimpleNamespace(backend=backend, state=lambda key: None)
    out = Client.display_state(client, "target")
    assert out["idle_restore"] == {"activity": {"state": "error", "error": "test timeout"}, "recovered": False}
    backend._recovered_interjects.append({"_delivery_session_id": "target"})
    assert Client.display_state(client, "target")["idle_restore"]["recovered"] is True
    assert "idle_restore" not in Client.display_state(client, "other")
    backend._is_session_pinned.return_value = True
    assert "idle_restore" not in Client.display_state(client, "target")


def test_bootstrap_project_is_applied_before_preparation():
    backend = Mock()
    backend.tool_resources = None
    client = SimpleNamespace(backend=backend, _get_current_model_config=lambda: {},
                             _get_session_model_config=lambda sid: {})
    Client.initialize(client, workdir="/tmp/synthetic", project="fixture")
    backend.initialize.assert_called_once()
    assert backend._current_project == "fixture"
