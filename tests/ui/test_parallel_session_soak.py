"""持续切换三个活跃会话，跨过回收时限后核对流式卡片及落盘正文。"""

import os
from types import SimpleNamespace

import pytest

from tests.ui.test_unified_session_flow import flow as flow


@pytest.mark.ui
@pytest.mark.stress
def test_parallel_session_soak(flow, monkeypatch):
    mw, qtbot, backend, svc = flow["mw"], flow["qtbot"], flow["backend"], flow["svc"]
    monkeypatch.setattr(svc.policy, "max_parallel_runs", 3)
    monkeypatch.setattr(svc.policy, "max_runtimes", 2)
    monkeypatch.setattr(svc.policy, "idle_ttl_s", 0.1)
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    ids, engines, questions, parts = {}, {}, {}, {}
    for key in "ABC":
        mw._create_new_session(force_in_place=True)
        sid = ids[key] = mw._current_session_id
        flow["history_sids"].add(sid)
        engine = engines[key] = flow["engines"][sid]
        mw._on_send_clicked(f"问题-{key}")
        qtbot.waitUntil(lambda: bool(engine.sent) and mw.__dict__.get("_submitting_reply_token") is None)
        source = backend.session_runner(sid).session
        source.add_user_message(f"问题-{key}", _turn_id=engine.sent[0][1]["_turn_id"])
        questions[key] = dict(source.messages[-1])
        engine.emit("user_added", source)
        parts[key] = [f"[{key}开始]"]
        worker = SimpleNamespace(_current_session_messages=list(source.messages), _partial=parts[key][0])
        engine.get_current_worker = lambda w=worker: w
        engine.emit("content_received", parts[key][0])
    steps = int(os.getenv("DRIFOX_SOAK_STEPS", "30"))
    for i in range(steps):
        current = "ABCBAC"[i % 6]
        mw._switch_to_session_by_id(ids[current])
        assert mw._current_session_id == ids[current] and mw._is_streaming, (i, current)
        assert not set(svc.sweep()).intersection(ids.values())
        for key, engine in engines.items():
            assert not engine.cleaned and engine.is_streaming
            worker = engine.get_current_worker()
            if i % 13 == 0 and key == "A":
                # 当前调用遇到断流，三个会话中只有 A 需要撤回失败的尾段。
                stale = f"[过期{i}]"
                worker._partial += stale
                engine.emit("content_received", stale)
                worker._retry_snapshot = ("Timeout", 1, 3, 0.1)
                engine.emit("retry_status", *worker._retry_snapshot)
                parts[key].clear()
                worker._partial = ""
                engine.emit("output_phase_finished", "retry")
                worker._retry_snapshot = None
                engine.emit("retry_resolved")
            parts[key].append(f"[{key}{i}]")
            engine.get_current_worker()._partial = "".join(parts[key])
            engine.emit("content_received", parts[key][-1])
        card = mw._current_assistant_card
        qtbot.waitUntil(lambda: parts[current][-1] in card.get_plain_text())
        assert "".join(parts[current]) == card.get_plain_text().strip(), (i, current)
        if steps > 100:
            qtbot.wait(110)
    for key, engine in engines.items():
        text = "".join(parts[key])
        engine.emit("messages_updated", [questions[key], {"role": "assistant", "content": text}])
        engine.emit("stream_finished", text)
    qtbot.waitUntil(lambda: not any(backend.session_removal_busy(sid) for sid in ids.values()))
    for key, sid in ids.items():
        record = mw.history_manager.get_session_by_session_id(sid, cache_messages=False)
        assert [msg.get("content") for msg in record["messages"]] == [f"问题-{key}", "".join(parts[key])]
        assert len(engines[key].sent) == 1
        assert not engines[key].stop_calls


@pytest.mark.ui
def test_retry_after_switch(flow, monkeypatch):
    from tests.ui.test_unified_session_flow import _start_first_turn

    mw, qtbot = flow["mw"], flow["qtbot"]
    session, engine = _start_first_turn(flow, monkeypatch)
    sid = session.session_id
    source = flow["backend"].session_runner(sid).session
    source.add_user_message("第一问", _turn_id=engine.sent[0][1]["_turn_id"])
    engine.emit("user_added", source)
    worker = SimpleNamespace(_current_session_messages=list(source.messages), _partial="前台")
    engine.get_current_worker = lambda: worker
    engine.emit("content_received", "前台")
    qtbot.waitUntil(lambda: mw.__dict__.get("_submitting_reply_token") is None)
    other, other_engine = _start_first_turn(flow, monkeypatch)
    worker._partial += "后台"
    engine.emit("content_received", "后台")
    worker._retry_snapshot = ("Timeout", 1, 3, 5)
    engine.emit("retry_status", *worker._retry_snapshot)
    mw._switch_to_session_by_id(sid)
    qtbot.waitUntil(lambda: mw._current_session_id == sid and mw._is_streaming)
    card = mw._current_assistant_card
    assert card.get_plain_text().strip() == "前台后台"
    worker._partial = "新答案"
    engine.emit("output_phase_finished", "retry")
    engine.emit("content_received", "新答案")
    engine.emit("retry_resolved")
    qtbot.waitUntil(lambda: "新答案" in card.get_plain_text())
    assert card.get_plain_text().strip() == "新答案"
    assert other_engine.is_streaming and other.session_id != sid
