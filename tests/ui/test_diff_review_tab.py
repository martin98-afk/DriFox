"""验证差异打开右侧工作台、复用标签和保留对话草稿。"""

import pytest
from PyQt5 import sip
from PyQt5.QtCore import Qt

from app.utils.diff_html import DiffHtmlGenerator
from app.widgets.ui_helpers import show_diff_viewer


@pytest.mark.ui
def test_chat_review_tab_lifecycle(ui_app, qtbot):
    host, owner = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not owner._initialization_in_progress, timeout=30000)
    assert "diff" in owner._function_command_handlers
    html = DiffHtmlGenerator.generate_html_report("--- a/x.py\n+++ b/x.py\n@@ -2 +2 @@\n-old\n+new")
    owner.input_area.setPlainText("已有草稿")
    host.set_workbench_visible(False, animate=False)
    view = show_diff_viewer(owner, html)
    panel = host.workbench_panel
    qtbot.waitUntil(lambda: view.isVisible() and owner.input_area.isVisible(), timeout=10000)
    assert panel.current_tab_id() == view.tab_id
    assert view.testAttribute(Qt.WA_TranslucentBackground)
    assert show_diff_viewer(owner, html) is view
    assert view.bridge.appendDraft("审阅 x.py（新版第 2 行）\n> new\n请补充边界检查") == ""
    assert owner.input_area.toPlainText().startswith("已有草稿\n\n审阅 x.py")
    original_session = owner._current_session_id
    owner._current_session_id = "other-session"
    owner._push_workbench_updates()
    assert not panel.has_card_tab(view.tab_id)
    assert view.bridge.appendDraft("错误会话")
    assert "错误会话" not in owner.input_area.toPlainText()
    owner._current_session_id = original_session
    owner._push_workbench_updates()
    assert panel.has_card_tab(view.tab_id)
    button = panel._tab_buttons[panel._tab_id_index(view.tab_id)]
    button.close_clicked.emit(view.tab_id)
    qtbot.waitUntil(lambda: sip.isdeleted(view))
    assert not panel.has_card_tab(view.tab_id)
    assert "请补充边界检查" in owner.input_area.toPlainText()
