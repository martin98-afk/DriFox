"""通过真实 Qt 能力池切换两个隔离会话，执行器使用本地合成回复。"""

import pytest

from tests.ui.test_unified_session_flow import _seed_session, flow  # noqa: F401


@pytest.mark.ui
def test_active_switch_and_background_status(flow, monkeypatch):
    from drifox_zero.capabilities import bootstrap
    from drifox_zero.capabilities.registry import CapabilityRegistry

    mw, qt = flow["mw"], flow["qtbot"]
    a, b = "cap-scope-a", "cap-scope-b"
    for sid in (a, b):
        flow["seeded"].add(sid)
        flow["history_sids"].add(sid)
        _seed_session(mw, sid, sid, [{"role": "user", "content": sid}, {"role": "assistant", "content": "ok"}])
    bootstrap.ensure_registered("ui")
    registry = CapabilityRegistry.get_instance()
    pool = registry.build_pool(
        plugin="session-scope-test", host=mw, surface="ui",
        declared={"session.active", "session.manage", "session.lifecycle", "session.focus"},
    )
    active = pool["session.active"]
    select = pool["session.manage"]["select"]
    status = pool["session.lifecycle"]()["status"]
    monkeypatch.setattr(mw, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    try:
        assert select(a)
        snap = active("open")
        assert snap["session_id"] == a
        seen = []
        close = active("events", session_id=a, callback=seen.append)
        mw.backend.ui_session_event.emit(a, {"type": "probe", "seq": 7, "private": object()})
        assert seen[-1] == {"session_id": a, "type": "probe", "seq": 7}
        with pytest.raises(ValueError):
            active("send", session_id=a, text="  /command")
        active("draft", session_id=a, text="未发送草稿", expected=snap["draft"])
        assert active("send", session_id=a, text="合成请求")["accepted"]
        qt.waitUntil(lambda: a in flow["engines"] and bool(flow["engines"][a].sent))
        assert active("state", session_id=a)["draft"] == "未发送草稿"
        assert not active("stop", session_id=a, request_id="stale")["accepted"]
        assert select(b)
        assert active("open")["session_id"] == b
        seen.clear()
        mw.backend.ui_session_event.emit(a, {"type": "late"})
        mw.backend.ui_session_event.emit(b, {"type": "other"})
        assert not seen
        close()
        assert status(a, mw._window_id)["busy"]
        assert not status(b, mw._window_id)["busy"]
        assert status(a, "another-window") == {}
        with pytest.raises(PermissionError):
            active("draft", session_id=a, text="错误写入", expected="")
        assert active("state", session_id=b)["draft"] != "错误写入"
        assert not pool["session.focus"]("unknown-window", a)
        flow["engines"][a].emit("stream_finished", "完成")
        qt.waitUntil(lambda: not status(a, mw._window_id)["busy"])
    finally:
        registry.release_plugin("session-scope-test")
