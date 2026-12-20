# -*- coding: utf-8 -*-
"""临时真窗探针：新建会话后当前会话是否被切回旧会话（用完删除）。"""

import pytest

pytestmark = pytest.mark.ui


def test_tmp_new_chat_probe(ui_app, qtbot):
    tm = ui_app["tm"]
    mw = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not mw._initialization_in_progress, timeout=30000)

    sm = mw.session_manager
    s = sm.get_current_session()
    sid_old = s.session_id
    s.messages = [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}] * 39
    mw.history_manager.save_session(
        messages=s.messages, title="旧会话",
        session_id=sid_old, project=(getattr(mw, "_current_project", "") or "默认项目"),
    )
    mw.history_manager.flush()
    mw._display_current_session()
    qtbot.wait(300)
    print("before", sm.get_current_session().session_id, len(sm.get_current_session().messages))

    tm.enter_new_chat()
    cur = sm.get_current_session()
    print("after_new", cur.session_id, len(cur.messages))

    for i in range(6):
        qtbot.wait(500)
        cur = sm.get_current_session()
        print("t", (i + 1) * 0.5, cur.session_id, len(cur.messages))

    tm.enter_new_chat()
    cur = sm.get_current_session()
    print("second_new", cur.session_id, len(cur.messages))
    print("is_noop_now", tm._new_chat_is_noop(mw))
