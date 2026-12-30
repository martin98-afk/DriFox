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


def test_deleted_method_points_to_old_source_and_identifies_the_callback():
    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    text = OpenAIChatToolWindow._reload_failure_detail(
        {"file": "main_widget.py", "line": 28448, "reason": "definition_removed", "symbol": "Window.toggle"}
    )
    assert text == "main_widget.py（旧版第 28448 行） 删除了运行中的定义 Window.toggle"


def test_monitor_distinguishes_updated_files_from_older_failures():
    from plugins.qt_frontend.widgets.cards.settings.plugin_runtime_monitor import _describe

    data: dict = dict.fromkeys(
        ("dependencies", "dependents", "consumers", "bindings", "published", "tasks", "metrics"), ()
    )
    data.update(
        name="qt_frontend",
        title="Qt",
        source="system",
        version="1",
        enabled=True,
        scopes=1,
        resources=0,
        reason="",
        issues={},
        components={},
        reload={
            "state": "partial",
            "stage": "commit",
            "generation": 2,
            "error_type": "",
            "applied": ["widgets/cards/card_dock_handle.py"],
            "pending": ["main_widget.py"],
        },
    )
    text = _describe(data)
    assert "部分更新已生效" in text and "失败" not in text
    assert "已更新 · widgets/cards/card_dock_handle.py" in text
    assert "仍用旧版 · main_widget.py" in text
