# -*- coding: utf-8 -*-
"""热重载拒载提示的机读原因转可读文案。"""


def test_reload_failure_detail_maps_reason_and_location():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    text = OpenAIChatToolWindow._reload_failure_detail(
        {"file": "widgets/tab_hover_card.py", "line": 17, "reason": "incompatible_structure",
         "reason_detail": "initialization_changed"}
    )
    assert text == "widgets/tab_hover_card.py:17 模块初始化语句改变"
    assert OpenAIChatToolWindow._reload_failure_detail(
        {"file": "a.py", "reason": "import_unavailable"}
    ) == "a.py 导入的模块尚未就绪"
    assert OpenAIChatToolWindow._reload_failure_detail({"file": "b.py", "reason_detail": "import_changed"}) == (
        "b.py 模块顶层导入改变"
    )
    assert OpenAIChatToolWindow._reload_failure_detail({}) == ""
