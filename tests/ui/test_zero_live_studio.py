"""只在隔离副本加载工坊。旧窗口已启动后再创建整窗布局和交互控件。"""

import pytest

from tools.verify_zero_reload import verify
from tools.verify_zero_studio import prepare


@pytest.mark.ui
def test_desktop_recompose_while_running():
    result = verify(scenario=prepare)
    assert result["same_process"] and result["native"] and result["rebuilt"]
    assert result["rollback"] == 99 and result["design"]["error"] == ""
    assert all(result[key] for key in ("denied_wrong_session", "denied_child", "denied_undeclared", "denied_withdrawn", "denied_stale_generation"))


@pytest.mark.ui
def test_user_layout_plugin_from_data_directory():
    from tools.verify_zero_user_layout import prepare as user_plugin

    result = verify(scenario=user_plugin)
    assert result["user"] and result["click"] and result["rollback"] and result["restored"] and result["background"]
    assert result["constructor_rollback"]



@pytest.mark.ui
def test_atomic_user_layout_preserves_instance_scope_and_state():
    from tools.verify_zero_atomic_layout import prepare as atomic_plugin

    result = verify(scenario=atomic_plugin)
    assert result == dict(faults=7, instance=True, scope=True, module=True, state=True, restored=True, reentry=True, revoke=True, mount_ledger=True)
