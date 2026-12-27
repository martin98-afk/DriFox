"""只在隔离副本加载工坊。旧窗口已启动后再创建整窗布局和交互控件。"""

import pytest

from tools.verify_zero_reload import verify
from tools.verify_zero_studio import prepare


@pytest.mark.ui
def test_desktop_recompose_while_running():
    result = verify(scenario=prepare)
    assert result["same_process"] and result["native"] and result["rebuilt"]
    assert result["rollback"] == 99 and result["design"]["error"] == ""
