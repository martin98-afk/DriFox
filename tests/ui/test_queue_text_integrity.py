"""用真实输入框与排队卡片验证多行输入是否逐字传递。"""

import pytest

from tests.core.test_message_log import store as store
from tests.ui.test_followup_completion_order import send_queue
from tests.ui.test_unified_session_flow import _start_first_turn, flow as flow

pytestmark = pytest.mark.ui
CODE = "    if ready:\n        run()  \n"


@pytest.mark.parametrize("edit", [False, True])
def test_multiline_queue_preserves_indentation_and_final_newline(flow, monkeypatch, edit):
    mw, qtbot = flow["mw"], flow["qtbot"]
    session, engine = _start_first_turn(flow, monkeypatch)
    send_queue(mw, "原文\n第二行" if edit else CODE)
    qtbot.waitUntil(lambda: bool(mw._pending_entries_for(session.session_id)))
    if edit:
        card = mw._queue_message_card
        card._begin_edit(card._rows()[0])
        editor = card._editor
        editor.selectAll()
        editor.insertPlainText(CODE)
        card._commit_edit(editor)
    engine.emit("stream_finished", "第一轮结束")
    qtbot.waitUntil(lambda: len(engine.sent) == 2)
    engine.emit("stream_finished", "第二轮结束")
    assert engine.sent[1][0] == CODE


def test_history_preserves_indentation_in_memory_and_sqlite(store):
    from plugins.qt_frontend.widgets.conversation.attachment_input_mixin import AttachmentInputMixin

    mirror = []
    for value in (CODE, CODE, CODE.lstrip(), "  单行  ", "单行"):
        assert store.add_input_history(value)
        mirror = AttachmentInputMixin._merge_input_history_cache(mirror, value)
    expected = ["单行", CODE.lstrip(), CODE]
    assert [row["text"] for row in store.get_input_history()] == expected
    assert [row["text"] for row in mirror] == expected
