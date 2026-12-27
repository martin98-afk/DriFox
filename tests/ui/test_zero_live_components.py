"""验证真实窗口内两个独立模块的更新和失败恢复。"""

import pytest

from tools.verify_zero_components import prepare
from tools.verify_zero_reload import verify


@pytest.mark.ui
def test_desktop_live_components():
    result = verify(scenario=prepare)
    assert result["partial"]["pending"] == ["loaders/isolated_ui.py"]
    assert result["partial"]["applied"] == ["widgets/context_usage_ring.py"]
    assert result["rollback"] == "health"
    assert result["added"] == "QuickProbe" and result["tree"]["frontend_generation"] == 2
    assert result["recovered"] == "committed"
