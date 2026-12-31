"""持续切换三个活跃会话，跨过回收时限后核对流式卡片及落盘正文。"""

import os
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from tests.runtime_probe import runtime_port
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
        worker = runtime_port([], source.messages, {}, session_id=sid)
        engine.get_current_worker = lambda w=worker: w
        for name in ("content_received", "output_phase_finished", "retry_status", "retry_resolved"):
            getattr(worker, name).connect(engine.callbacks[name])
        worker._emit(dict(type="delta", text=parts[key][0]))

    def emit_batch(key, step):
        worker = engines[key].get_current_worker()
        retry = step % 13 == 0 and key == "A"
        if retry:
            worker._emit(dict(type="delta", text=f"[过期{step}]"))
            worker.retry_status.emit("Timeout", 1, 3, 0.1)
            parts[key].clear()
        parts[key].append(f"[{key}{step}]")
        worker._emit(dict(type="delta", text=parts[key][-1]))
        if retry:
            worker.retry_resolved.emit()

    steps = int(os.getenv("DRIFOX_SOAK_STEPS", "30"))
    with ThreadPoolExecutor(max_workers=3) as pool:
        for i in range(steps):
            current = "ABCBAC"[i % 6]
            # 切换时交替覆盖已处理、尚未处理两种情况。
            futures = [pool.submit(emit_batch, key, i) for key in engines]
            for future in futures:
                future.result(timeout=3)
            if i % 2:
                qtbot.wait(12)
            mw._switch_to_session_by_id(ids[current])
            assert mw._current_session_id == ids[current] and mw._is_streaming, (i, current)
            assert not set(svc.sweep()).intersection(ids.values())
            assert all(not e.cleaned and e.is_streaming for e in engines.values())
            card = mw._current_assistant_card
            qtbot.wait(110 if steps > 100 else 18)
            assert "".join(parts[current]) == card.get_plain_text().strip(), (i, current)
    for key, engine in engines.items():
        text = "".join(parts[key])
        assert svc.frontend_snapshot(ids[key])["stream"]["text"] == text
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


@pytest.mark.ui
@pytest.mark.parametrize("retry", [False, True])
@pytest.mark.parametrize("reasoning", [False, True])
def test_queued_preview_after_switch(flow, monkeypatch, retry, reasoning):
    """后台线程已写入预览，但主线程切回时该批回调还排在事件队列里。"""
    from threading import Thread

    from tests.ui.test_unified_session_flow import _start_first_turn

    mw, qtbot = flow["mw"], flow["qtbot"]
    session, engine = _start_first_turn(flow, monkeypatch)
    sid = session.session_id
    source = flow["backend"].session_runner(sid).session
    source.add_user_message("第一问", _turn_id=engine.sent[0][1]["_turn_id"])
    engine.emit("user_added", source)
    worker = runtime_port([], source.messages, {}, session_id=sid)
    engine.get_current_worker = lambda: worker
    for name in ("content_received", "reasoning_content_received", "output_phase_finished"):
        getattr(worker, name).connect(engine.callbacks[name])
    worker._emit(dict(type="delta", text="第一段"))
    qtbot.waitUntil(lambda: mw.__dict__.get("_submitting_reply_token") is None)
    _, other = _start_first_turn(flow, monkeypatch)
    qtbot.waitUntil(lambda: mw.__dict__.get("_submitting_reply_token") is None)

    def push():
        if retry:
            worker.retry_status.emit("Timeout", 1, 3, 0.1)
        if reasoning:
            worker._emit(dict(type="reasoning", text="推理一"))
            worker._emit(dict(type="reasoning", text="推理二"))
        worker._emit(dict(type="delta", text="第二段"))
        worker._emit(dict(type="delta", text="第三段"))

    thread = Thread(target=push)
    thread.start()
    thread.join(3)
    assert not thread.is_alive()
    expected = ("" if retry else "第一段") + "第二段第三段"
    assert worker._partial == expected
    mw._switch_to_session_by_id(sid)
    qtbot.waitUntil(lambda: mw._current_session_id == sid and mw._is_streaming)
    # 服务接到排队事件后，故意在合并投递结束前继续发送相同文字。
    qtbot.waitUntil(lambda: flow["svc"].frontend_snapshot(sid)["stream"]["text"] == expected)
    worker._emit(dict(type="delta", text="第三段"))
    qtbot.wait(50)
    expected += "第三段"
    assert other.is_streaming
    assert flow["svc"].frontend_snapshot(sid)["stream"]["text"] == expected
    from plugins.qt_frontend.main_widget import _card_round_snapshot_texts

    assert _card_round_snapshot_texts(mw._current_assistant_card) == (expected, "推理一推理二" if reasoning else "")
