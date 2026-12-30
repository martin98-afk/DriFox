"""启动壳补建时，首个同步布局就应按设置落位左侧栏。"""

import pytest
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets.tab_manager_window import (
    _DEFAULT_PANEL_WIDTH,
    _FRAME_PADDING_X,
    TabManagerWindow,
    base_settings,
)


@pytest.mark.parametrize("collapsed", [False, True])
@pytest.mark.parametrize("shell_visible", [True, False])
def test_first_sidebar_layout_uses_saved_state(qtbot, monkeypatch, collapsed, shell_visible):
    monkeypatch.setattr(TabManagerWindow, "_instance", None)
    monkeypatch.setattr(base_settings().ui_sidebar_collapsed, "value", collapsed)
    window = TabManagerWindow.create_instance()
    qtbot.addWidget(window)
    window.resize(1100, 800)
    if shell_visible:
        window.show()
        qtbot.wait(1)  # 启动壳先显示；随后同步补建主界面。

    window.show_boot_placeholder()
    window.complete_construction()

    panel = window._tab_panel
    expected = panel._collapsed_min_width if collapsed else _DEFAULT_PANEL_WIDTH

    def assert_sidebar():
        assert window._splitter.sizes()[0] == expected + _FRAME_PADDING_X
        assert panel.width() == expected
        assert panel._collapsed is collapsed

    if shell_visible:
        assert_sidebar()
    else:
        qtbot.wait(1)  # 动画仍覆盖主窗口，启动定时器可以先运行。

    window.adopt_draft_window(QWidget())
    window.remove_boot_placeholder()
    window._mark_first_window_ready()
    if not shell_visible:
        assert not window.isVisible()
        window.show()
    assert_sidebar()
