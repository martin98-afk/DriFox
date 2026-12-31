"""单视图多会话切换、关闭与交接回归。"""

from threading import Thread

import pytest

from tests.ui.test_unified_session_flow import flow  # noqa: F401

pytestmark = pytest.mark.ui

SCENARIOS = [
    "temp_branch",
    "temp_close",
    "handoff",
    "stash",
    "dismiss",
    "close",
    "archive",
    "queued",
    "binding",
    "missing",
    "new_session",
    "bg_error",
    "cooldown",
]


@pytest.mark.parametrize("history_provider", ["provider-a", "provider-b"])
def test_new_chat_uses_last_manual_model_after_history_switch(flow, monkeypatch, history_provider):
    """手选后打开另一段历史，再新建时按钮、会话和首发请求都应回到手选模型。"""
    from types import SimpleNamespace

    from tests.ui.test_unified_session_flow import _seed_session

    mw, tm, qtbot = flow["mw"], flow["tm"], flow["qtbot"]
    configs = {
        cid: {"provider_name": cid, "模型名称": "old-model", "模型列表": ["old-model", "chosen-model"]}
        for cid in ("provider-a", "provider-b")
    }
    monkeypatch.setattr(mw.cfg, "llm_saved_providers", SimpleNamespace(value=configs))
    monkeypatch.setattr(mw.cfg, "llm_selected_model", SimpleNamespace(value="provider-a"))
    monkeypatch.setattr(mw.cfg, "set", lambda item, value, **kw: setattr(item, "value", value))
    monkeypatch.setattr(mw, "_update_balance_display", lambda: None)
    monkeypatch.setattr(mw, "_valid_configs", {})
    monkeypatch.setattr(mw, "_current_provider_name", "")
    monkeypatch.setattr(mw, "_current_model_name", "")
    mw._load_model_configs(force_global=True)
    for sid, provider, model in (
        ("history-choice", history_provider, "old-model"),
        ("manual-choice", "provider-b", "chosen-model"),
    ):
        _seed_session(mw, sid, sid, [{"role": "user", "content": "已有消息"}])
        flow["seeded"].add(sid)
        mw._switch_to_session_by_id(sid)
        mw._on_model_selected_from_popup(provider, model)
    mw._switch_to_session_by_id("history-choice")
    assert (mw._current_provider_name, mw._current_model_name) == (history_provider, "old-model")

    assert tm.enter_new_chat() is mw
    sid = mw._current_session_id
    flow["seeded"].add(sid)
    assert (mw._current_provider_name, mw._current_model_name) == ("provider-b", "chosen-model")
    assert "chosen-model" in mw.current_model_btn.toolTip()
    assert mw.session_manager.get_current_session().metadata["model"]["model_name"] == "chosen-model"
    assert mw._get_session_model_config("history-choice")["模型名称"] == "old-model"
    mw._on_send_clicked("新建后首发")
    qtbot.waitUntil(lambda: bool(flow["engines"][sid].sent))
    request = flow["engines"][sid].sent[-1][1]["_llm_config"]
    assert (request["config_id"], request["模型名称"]) == ("provider-b", "chosen-model")
    flow["engines"][sid].emit("stream_finished", "完成")


@pytest.mark.parametrize("mode", SCENARIOS)
def test_session_lifecycle(flow, mode, monkeypatch):
    from plugins.foundation.infra.ui_event_bus import EV_SESSION_BOUND, UIEventBus
    from tests.ui.test_unified_session_flow import _seed_session

    mw, tm, svc, engines, qt, be = [flow[k] for k in ("mw", "tm", "svc", "engines", "qtbot", "backend")]
    a, b = mode + "-A", mode + "-B"
    for sid in (a, b):
        _seed_session(mw, sid, sid, [{"role": "user", "content": "start"}, {"role": "assistant", "content": "reply"}])
        flow["seeded"].add(sid)
    mw._switch_to_session_by_id(a)
    qt.wait(100)
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    if mode == "queued":
        monkeypatch.setattr(svc.policy, "max_parallel_runs", 1)
    assert be.send_message_to_engine("first")
    eng = engines[a]
    if mode in ("close", "dismiss"):
        mw._enqueue_pending_message("queued-A", [], None, None)
    if mode == "stash":
        from plugins.session_backend.core.conversation.backend import _put_hook_message

        _put_hook_message(
            be._hook_message_queue,
            {"_interject": True, "_delivery_session_id": a, "_interject_text": "A-only", "_turn_id": "test-a"},
        )
        # 模拟停止 A 后，等待异步回调期间切到 B。
        mw._on_stop_clicked(finalize_in_background=False)
    bound, errors = [], []
    bus = UIEventBus.get_instance()

    def observe(payload):
        bound.append(payload["session_id"])

    def observe_error(payload):
        errors.append(payload["session_id"])

    bus.subscribe(EV_SESSION_BOUND, observe)
    bus.subscribe("conversation_error", observe_error)
    try:
        tm._bind_session(b)
        qt.wait(100)
        assert mw._current_session_id == b
        if mode == "binding":
            assert bound == [b], bound
        if mode == "missing":
            bound.clear()
            ok = tm.activate_session_window("missing-xyz")
            assert not ok and not bound, (ok, bound, mw._current_session_id)
        if mode == "new_session":
            bound.clear()
            tm.enter_new_chat()
            qt.wait(150)
            flow["history_sids"].add(mw._current_session_id)
            assert bound == [mw._current_session_id], bound
        if mode in ("close", "dismiss"):
            if mode == "dismiss":
                eng.emit("error", "probe failure")
                qt.wait(100)
            idx = tm._activity_strip.index_of(a)
            assert idx >= 0
            tm._on_tab_close_requested(idx)
            qt.wait(250)
            assert len(eng.sent) == 1, ([x[0] for x in eng.sent], svc.snapshot(a), eng.stop_calls)
        if mode == "archive":
            assert not mw._archive_session_by_id(a)
            assert svc.snapshot(a)["running"]
            assert mw.history_manager.find_index_by_session_id(a) is not None
        if mode == "stash":
            mw.input_area.clear()
            mw._on_send_clicked("B-test")
            qt.wait(150)
            assert engines[b].sent
            mw._on_stop_clicked()
            qt.wait(500)
            assert "A-only" not in mw.input_area.toPlainText(), mw.input_area.toPlainText()
            mw._switch_to_session_by_id(a)
            qt.waitUntil(lambda: mw.input_area.toPlainText().count("A-only") == 1, timeout=2500)
            assert not be.take_recovered_interjects(a)
        if mode == "queued":
            mw._on_send_clicked("queued-B")
            qt.wait(200)
            assert svc.pending_count(b) == 1
            mw._create_new_session(close_history=True, force_in_place=True)
            flow["history_sids"].add(mw._current_session_id)
            eng.emit("stream_finished", "ok")
            qt.wait(200)
            assert [x[0] for x in engines[b].sent] == ["queued-B"], svc.snapshot(b)
        if mode == "cooldown":
            mw._schedule_pending_recheck(a)
            mw._schedule_pending_recheck(b)
            assert {a, b} <= mw._team_pending_recheck, mw._team_pending_recheck
        if mode == "bg_error":
            eng.emit("error", "test-error")
            qt.wait(120)
            assert a in errors, (errors, svc.snapshot(a))
        if mode.startswith("temp_"):
            tm.enter_new_chat(temp_scope=True)
            qt.wait(100)
            temp = mw.session_manager.get_current_session()
            assert temp.is_temp
            temp.messages = [{"role": "user", "content": "temporary"}]
            tsid = temp.session_id
            flow["seeded"].add(tsid)
            assert be.send_message_to_engine("temp-run")
            mw._switch_to_session_by_id(b)
            qt.wait(100)
            if mode == "temp_close":
                assert not mw._close_temp_session(tsid)
                assert svc.snapshot(tsid)["running"]
                engines[tsid].emit("stream_finished", "done")
                qt.waitUntil(lambda: not be.session_removal_busy(tsid), timeout=2500)
                assert mw._close_temp_session(tsid)
                assert not be.owns_session(tsid) and not svc.runtime_alive(tsid)
                assert mw._current_session_id == b
            else:
                idx = tm._activity_strip.index_of(tsid)
                assert idx >= 0
                tm._on_tab_branch_requested(idx)
                qt.wait(200)
                new = mw.session_manager.get_current_session()
                flow["history_sids"].add(new.session_id)
                mw.history_manager.flush()
                record = mw.history_manager.get_session_by_session_id(new.session_id, cache_messages=False)
                assert not any(m.get("content") == "temporary" for m in (record or {}).get("messages", [])), (
                    mw._is_temp_scope,
                    new.is_temp,
                    "临时文本已进入普通历史",
                )
        if mode == "handoff":
            from plugins.session_backend.core.conversation.action_queue import get_action_queue

            q = get_action_queue()
            wid = mw._window_id
            q.clear(wid)

            def enqueue_bundle():
                for act in ["interrupt", "new", "send"]:
                    q.enqueue(wid, act, {"expected_session_id": a, "text": "handoff-send", "ephemeral": False})

            job = Thread(target=enqueue_bundle)
            job.start()
            job.join()
            mw._drain_action_queue()
            qt.wait(200)
            c = mw._current_session_id
            flow["history_sids"].add(c)
            assert c not in (a, b) and engines[c].sent
            engines[c].emit("stream_finished", "ok")
            qt.wait(200)
            mw._handle_action_send({"expected_session_id": a, "text": "for-A-only", "ephemeral": False})
            qt.wait(200)
            assert "for-A-only" not in [x[0] for x in engines[c].sent], [x[0] for x in engines[c].sent]
    finally:
        mw._pending_message_queue = []
        bus.unsubscribe(EV_SESSION_BOUND, observe)
        bus.unsubscribe("conversation_error", observe_error)
        if eng.is_streaming:
            eng.emit("stream_finished", "ok")
        qt.wait(100)


def test_handoff_tool_targets_only_created_session(flow, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from plugins.session_backend.core.conversation.action_queue import get_action_queue
    from plugins.tool_backend.execution.execution_context import activate_tool_context, reset_tool_context
    from plugins.session_service.capabilities import tool_core
    from tests.plugins.test_handoff_plugin_hooks import _load_hook
    from tests.plugins.test_handoff_plugin_tool import _load_tool
    from tests.ui.test_unified_session_flow import _seed_session

    mw, be, engines, qt = [flow[k] for k in ("mw", "backend", "engines", "qtbot")]
    a, b = "atomic-source", "other-session"
    for sid in (a, b):
        _seed_session(mw, sid, sid, [{"role": "user", "content": sid}])
        flow["seeded"].add(sid)
    mw._switch_to_session_by_id(a)
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    assert be.send_message_to_engine("write handoff")
    mw._switch_to_session_by_id(b)
    hook = _load_hook("inject_handoff.py")
    monkeypatch.setattr(hook, "_data_dir", lambda: tmp_path)
    seen = []

    def trigger(name, context, **kwargs):
        if name != "SessionStart":
            return []
        output = hook.hook(name, context)
        if output:
            seen.append((context["session_id"], output))
        return [SimpleNamespace(success=True, output=output, status_message="")]

    monkeypatch.setattr(be, "_hook_manager", SimpleNamespace(trigger_event=trigger))
    providers = {}
    tool_core.register(SimpleNamespace(register=lambda name, fn, **kw: providers.update({name: fn})))
    host = SimpleNamespace(_backend=be)
    submit = providers["session.handoff"](host)
    ctx = {
        "session_id": a,
        "tool_resources": host,
        "workdir": str(tmp_path),
        "capabilities": {"session.handoff": submit, "session.read": lambda: {"name": "title"}},
    }
    token = activate_tool_context(ctx)
    try:
        assert not submit(source_session_id=b, title="wrong", content="wrong", text="wrong")
        body = """## 任务目标
only-in-new-session
## 已完成
已修改 foo.py
## 关键上下文
版本 1
## 未决问题
无
## 剩余任务与下一步
验证 foo.py
## 用户偏好与约束
不要发布"""
        # 现场首稿 3431 字。长正文从工具入队到新会话接收都不得截断。
        body = body.replace("版本 1", "版本 1\n" + "完整交接依据。\n" * 800)
        result = _load_tool()._update_handoff_impl(body, switch=True, tool_ctx=ctx)
        assert result.end_turn, result.content
    finally:
        reset_tool_context(token)
    qt.wait(50)
    assert not seen and mw._current_session_id == b
    engines[a].emit("stream_finished", "complete")
    qt.waitUntil(lambda: any(sid not in (a, b) for sid in engines), timeout=3000)
    assert mw._current_session_id == b, "后台会话交接不得把当前查看的会话切走"
    target = next(sid for sid in engines if sid not in (a, b))
    flow["history_sids"].add(target)
    qt.waitUntil(lambda: bool(engines[target].sent))
    assert len(seen) == 1 and seen[0][0] == target and body in seen[0][1]
    assert len(engines[a].sent) == len(engines[target].sent) == 1
    assert not get_action_queue().peek(mw._window_id)
    engines[target].emit("stream_finished", "done")
    qt.wait(100)


def test_archive_releases_only_removed_session(flow):
    from tests.ui.test_unified_session_flow import _seed_session

    mw, be, svc, qt = [flow[k] for k in ("mw", "backend", "svc", "qtbot")]
    a, b = "remove-idle-A", "keep-B"
    for sid in (a, b):
        _seed_session(mw, sid, sid, [{"role": "user", "content": sid}])
        flow["seeded"].add(sid)
        mw._switch_to_session_by_id(sid)
    be.set_last_cache_stats({"cache": 1}, a)
    mw._input_draft_texts[a] = "drop me"
    mw._pending_message_queue = [{"id": "q", "session_id": a, "text": "never send"}]
    assert mw._archive_session_by_id(a)
    assert be.send_to_session(a, "too late") is None
    qt.waitUntil(lambda: not mw.history_manager.is_archiving(a), timeout=5000)
    assert not be.owns_session(a) and not svc.runtime_alive(a)
    assert be.session_runner(a) is None and not be.get_last_cache_stats(a)
    assert not mw._pending_entries_for(a) and a not in mw._input_draft_texts
    assert be._ui_session_id == b and mw._current_session_id == b and be.owns_session(b)


def test_history_switch_refreshes_composer_once_with_final_project(flow, monkeypatch):
    from tests.ui.test_unified_session_flow import _seed_session

    mw = flow["mw"]
    for sid in ("tray-A", "tray-B"):
        _seed_session(mw, sid, sid, [{"role": "user", "content": sid}, {"role": "assistant", "content": "ok"}])
        flow["seeded"].add(sid)
    mw._switch_to_session_by_id("tray-A")
    flow["qtbot"].wait(100)
    calls = []
    notify = mw._composer_tray.notify_entries_refresh

    def track():
        calls.append((mw._current_project, mw._project_tray.project))
        notify()

    monkeypatch.setattr(mw._composer_tray, "notify_entries_refresh", track)
    mw._switch_to_session_by_id("tray-B")
    assert calls == [("UI测试项目", "UI测试项目")]


def test_team_service_unavailable_does_not_interrupt_chat_cleanup(flow, monkeypatch):
    host = flow["mw"]
    completed = []

    def unavailable():
        raise PermissionError("团队服务正在重载")

    monkeypatch.setattr(host, "_sync_team_mail_on_stop", unavailable)
    monkeypatch.setattr(host, "_launch_background_finalize", lambda: completed.append("stop"))
    host._is_streaming = True
    host._on_stop_clicked()
    assert completed == ["stop"] and not host._is_streaming

    monkeypatch.setattr(host, "_finalize_injected_team_mails", unavailable)
    monkeypatch.setattr(host, "_drain_action_queue", lambda: completed.append("finish"))
    host._on_stream_finished("已回复")
    assert completed == ["stop", "finish"]
