"""只在隔离副本加载工坊。旧窗口已启动后再创建整窗布局和交互控件。"""

import pytest

from tools.verify_zero_reload import verify
from tools.verify_zero_studio import prepare


@pytest.mark.ui
def test_desktop_recompose_while_running():
    result = verify(scenario=prepare)
    assert result["same_process"] and result["native"] and result["rebuilt"]
    assert result["rollback"] == 99 and result["design"]["error"] == ""


@pytest.mark.ui
def test_user_layout_plugin_from_data_directory():
    from tools.verify_zero_user_layout import prepare as user_plugin

    result = verify(scenario=user_plugin)
    assert result["user"] and result["click"] and result["rollback"] and result["restored"] and result["background"]
