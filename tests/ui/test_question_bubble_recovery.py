"""会话切回和虚拟列表恢复时，提问必须先于回复出现。"""

import pytest

from tests.ui.test_history_first_paint import _card_state
from tests.ui.test_unified_session_flow import _seed_session, flow  # noqa: F401

pytestmark = pytest.mark.ui


@pytest.mark.parametrize("stage", ["user_added", "snapshot", "finished", "before_switch", "unanswered"])
def test_background_user_added_after_switch(flow, stage):
    """后台续发的预处理还未写入提问时切回，回复卡可能先于提问出现。"""
    mw, qtbot, backend = flow["mw"], flow["qtbot"], flow["backend"]
    sid = f"ui-late-question-{stage}"
    earlier = [{"role": "user", "content": "继续", "_turn_id": "first"}, {"role": "assistant", "content": "第一答"}]
    if stage == "unanswered":
        earlier.pop()
    _seed_session(mw, sid, "会话A", list(earlier))
    flow["seeded"].add(sid)
    assert backend.send_to_session(sid, "继续", _turn_id="next")
    engine = flow["engines"][sid]
    session = mw.backend.session_by_id(sid)
    source = backend.session_runner(sid).session
    assert source is not session
    if stage == "before_switch":
        source.add_user_message("继续", _turn_id="next")
        engine.emit("user_added", source)
    assert flow["tm"].activate_session_window(sid)
    qtbot.waitUntil(lambda: mw._is_streaming and mw._current_assistant_card is not None)
    answer = mw._current_assistant_card
    assert session is mw.session_manager.get_current_session()
    if stage != "before_switch":
        source.add_user_message("继续", _turn_id="next")
    else:
        assert session.messages[-1]["_turn_id"] == "next"
    if stage in ("user_added", "unanswered"):
        engine.emit("user_added", source)
    engine.emit("content_received", "第二答")
    viewport = mw.chat_scroll_area.viewport()

    def visible():
        return [(c["idx"], c["role"]) for c in _card_state(mw, viewport) if c["in_view"]]

    question_idx = len(earlier)
    expected = [(i, m["role"]) for i, m in enumerate(earlier)]
    expected.extend([(question_idx, "user"), (question_idx + 1, "assistant")])
    if stage in ("user_added", "unanswered"):
        qtbot.waitUntil(lambda: visible() == expected, timeout=2000)
        assert mw._current_assistant_card is answer

    completed = [*source.messages, {"role": "assistant", "content": "第二答"}]
    if stage == "finished":
        source.set_messages(completed)
    else:
        engine.emit("messages_updated", completed)
    if stage == "snapshot":
        qtbot.waitUntil(lambda: visible() == expected, timeout=2000)
    engine.emit("stream_finished", "第二答")
    qtbot.waitUntil(lambda: not mw._is_streaming and len(mw._message_batch) == len(expected))
    qtbot.waitUntil(lambda: visible() == expected, timeout=2000)
    assert [mw._batch_cards[i][0]._turn_id for i in (0, question_idx)] == ["first", "next"]
    assert mw._batch_cards[question_idx + 1] == [answer]
    assert answer._round_index == 1
    question = mw._batch_cards[question_idx][0]
    mw._jump_to_history_question(1)
    assert mw._batch_cards[question_idx] == [question]
    assert mw.chat_layout.count() == len(expected)


def test_first_send_switch_tabs_while_writing_user(flow, monkeypatch):
    """前台已建提问，预处理写入前后反复切换，不重复、不丢失。"""
    mw, qtbot, tm = flow["mw"], flow["qtbot"], flow["tm"]
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    mw._create_new_session(defer_session_start_hook=True)
    session = mw.session_manager.get_current_session()
    sid = session.session_id
    other = "ui-question-switch-other"
    _seed_session(mw, other, "会话B", [{"role": "user", "content": "其他会话"}])
    flow["seeded"].update((sid, other))
    mw._on_send_clicked("第一问")
    qtbot.waitUntil(lambda: bool(flow["engines"][sid].sent))
    engine = flow["engines"][sid]
    answer = mw._current_assistant_card
    turn = answer._turn_id
    for i in range(3):
        assert tm.activate_session_window(other)
        if i == 1:
            source = flow["backend"].session_runner(sid).session
            source.add_user_message("第一问", _turn_id=turn)
            engine.emit("user_added", source)
        assert tm.activate_session_window(sid)
        viewport = mw.chat_scroll_area.viewport()
        qtbot.waitUntil(
            lambda: [c["role"] for c in _card_state(mw, viewport) if c["in_view"]] == ["user", "assistant"],
            timeout=2000,
        )
        assert mw._current_assistant_card is answer
        assert mw._batch_cards[0][0]._turn_id == turn
        assert mw.chat_layout.count() == 2
    engine.emit("content_received", "继续输出")
    qtbot.waitUntil(lambda: "继续输出" in answer.get_plain_text(), timeout=2000)
    engine.emit("stream_finished", "继续输出")
    qtbot.waitUntil(lambda: not mw._is_streaming)
