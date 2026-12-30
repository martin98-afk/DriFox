"""在临时分发副本中重放跨文件开发、三路流式会话和用户插件换代。"""

import os
from pathlib import Path

import pytest

from tools.verify_zero_workflow import run


@pytest.mark.ui
def test_development_workflow_during_three_live_turns():
    plugin = os.environ.get("DRIFOX_TEST_SHOWCASE")
    result = run(showcase=Path(plugin) if plugin else None)
    stages = {item["step"]: item for item in result["stages"]}
    assert result["turns"] == 3 and result["drafts"] == 2 and result["clicks"] == 3
    assert result["burst"] == 12 and result["pid_changed"]
    assert stages["rejected"]["generation"] == stages["mounted"]["generation"]
    assert stages["partial"]["pending"] == ["isolated_ui.py"]
    assert stages["rolled-back"]["generation"] == stages["repaired"]["generation"]
    assert stages["last-save"]["generation"] > stages["rolled-back"]["generation"]
    assert stages["draft-protected"]["generation"] == stages["last-save"]["generation"]
    assert stages["removed"]["generation"] > stages["draft-protected"]["generation"]
    assert stages["restored"]["state"] == "committed" and not stages["restored"]["pending"]
    if plugin:
        assert False in result["community"] and result["community"][-1]
        assert stages["community"]["generation"] == stages["restored"]["generation"]
