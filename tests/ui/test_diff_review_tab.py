"""验证差异打开右侧工作台、复用标签和保留对话草稿。"""

import pytest
from PyQt5 import sip
from PyQt5.QtCore import Qt

from plugins.qt_frontend.utils.diff_html import DiffHtmlGenerator
from plugins.qt_frontend.utils.input_context import read_context
from plugins.qt_frontend.widgets.ui_helpers import show_diff_viewer


@pytest.mark.ui
def test_chat_review_tab_lifecycle(ui_app, qtbot):
    host, owner = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not owner._initialization_in_progress, timeout=30000)
    # 命令登记是首帧后的独立空闲任务，窗口构造完成时可能仍在排队。
    qtbot.waitUntil(lambda: "diff" in owner._function_command_handlers, timeout=30000)
    html = DiffHtmlGenerator.generate_html_report("--- a/x.py\n+++ b/x.py\n@@ -2 +2 @@\n-old\n+new")
    owner.input_area.setPlainText("已有草稿")
    host.set_workbench_visible(False, animate=False)
    view = show_diff_viewer(owner, html)
    panel = host.workbench_panel
    qtbot.waitUntil(lambda: view.isVisible() and owner.input_area.isVisible(), timeout=10000)
    assert panel.current_tab_id() == view.tab_id
    assert view.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    assert show_diff_viewer(owner, html) is view
    before = len(owner._attachments)
    assert view.bridge.appendDraft("审阅 x.py（新版第 2 行）", "审阅 x.py（新版第 2 行）\n> new\n请补充边界检查") == ""
    assert owner.input_area.toPlainText() == "已有草稿"
    assert len(owner._attachments) == before + 1
    added = owner._attachments[-1]
    assert read_context(added) == "审阅 x.py（新版第 2 行）\n> new\n请补充边界检查"
    original_session = owner._current_session_id
    owner._current_session_id = "other-session"
    owner._push_workbench_updates()
    assert not panel.has_card_tab(view.tab_id)
    assert view.bridge.appendDraft("错误会话", "错误会话")
    assert len(owner._attachments) == before + 1
    owner._current_session_id = original_session
    owner._push_workbench_updates()
    assert panel.has_card_tab(view.tab_id)
    button = panel._tab_buttons[panel._tab_id_index(view.tab_id)]
    button.close_clicked.emit(view.tab_id)
    qtbot.waitUntil(lambda: sip.isdeleted(view))
    assert not panel.has_card_tab(view.tab_id)
    assert added in owner._attachments
