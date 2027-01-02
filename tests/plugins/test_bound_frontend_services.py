"""实际使用 Qt 的能力绑定，不创建窗口。"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.session_backend.core.conversation.backend import ChatBackend
from plugins.qt_frontend.dependencies import model_selection, security_settings
from plugins.storage_backend.utils import project_transfer


def test_model_match_keeps_configuration_and_rejects_ambiguous_history():
    configs = {
        "a": {"provider_name": "A", "模型名称": "small", "模型列表": ["small", "x1", "x"]},
        "b": {"provider_name": "B", "模型名称": "small", "模型列表": ["small"]},
    }
    assert model_selection.query_target(configs, "b", "A:X") == ("a", "x", None)
    assert model_selection.provider_target(configs, "a", "x", "B", "") == ("b", "small")
    assert model_selection.history_target(configs, "small") is None
    assert model_selection.history_target(configs, "x", "B") == ("a", "x")
    assert model_selection.provider_target(configs, "a", "x", "unknown", "") is None


def test_project_transfer_conflict_and_untrusted_archive_path(tmp_path):
    source, workspace, outside = (tmp_path / name for name in ("source", "workspace", "outside"))
    source.mkdir()
    outside.mkdir()
    (source / "file").write_bytes(b"source")
    payload = dict(extract_dir=source, project_name="..", original_root=outside)
    result = project_transfer.restore_files(payload, workspace)
    assert Path(result["path"]).parent == workspace
    assert not list(outside.iterdir())
    (outside / "file").write_bytes(b"old")
    copy = project_transfer.restore_files(payload, workspace, outside)
    assert copy["conflict"]
    assert (Path(copy["path"]) / "file").read_bytes() == b"source"
    assert (outside / "file").read_bytes() == b"old"


def test_mode_update_rejects_invalid_permission():
    cfg = Mock()
    with pytest.raises(ValueError):
        security_settings.set_execution_mode(cfg, "invalid")
    cfg.set.assert_not_called()


def test_agent_permission_command_uses_bound_agent_and_copies_policy():
    backend = ChatBackend()
    controller = Mock()
    backend.set_tool_permission_controller(controller)
    assert not backend.apply_agent_permissions("missing")
    agent = SimpleNamespace(tools={"read": True}, permission={"edit": "ask"})
    backend.get_agent = lambda name: agent
    assert backend.apply_agent_permissions("sample")
    agent.tools.clear()
    controller.apply_agent.assert_called_once_with(
        agent_name="sample", agent_tools={"read": True}, agent_permission={"edit": "ask"}
    )
