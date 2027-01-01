"""通过首窗草稿和真实历史库验证桌面恢复，不依赖历史列表排序。"""

from types import SimpleNamespace

import pytest

from tests.ui.test_unified_session_flow import flow  # noqa: F401


@pytest.mark.ui
def test_reopen_selected_conversation_and_sidebars(flow, monkeypatch):
    from plugins.qt_frontend.widgets import desktop_state

    window, view, qtbot = flow["tm"], flow["mw"], flow["qtbot"]
    window.resize(1450, 800)
    for sid in ("selected", "newer"):
        messages = [{"role": "user", "content": sid}, {"role": "assistant", "content": "answer " + sid}]
        view.history_manager.save_session(session_id=sid, messages=messages, project="默认项目", title=sid)
        flow["history_sids"].add(sid)
    view.history_manager.flush()

    saved = {"session_id": "selected", "sidebar_collapsed": True, "workbench_visible": True}
    store = {"desktop_window": saved}
    monkeypatch.setattr(desktop_state, "base_state", SimpleNamespace(get=store.get, set=store.__setitem__))
    monkeypatch.setattr(window, "_windows", [])
    monkeypatch.setattr(window, "_window_to_index", {})
    monkeypatch.setattr(window, "_first_window_ready", False)
    monkeypatch.setattr(window, "_wb_startup_restored", False, raising=False)
    window.enable_desktop_state()
    try:
        window.adopt_draft_window(view)
        window._mark_first_window_ready()
        view._open_initial_session()
        qtbot.waitUntil(lambda: window._current_view_session_id() == "selected", timeout=8000)
        session = view.session_manager.get_current_session()
        assert session.messages[-1]["content"] == "answer selected"
        assert not view._is_new_chat_draft
        qtbot.waitUntil(lambda: window._tab_panel._collapsed and window.is_workbench_visible())
        assert window.workbench_panel._scope == "selected"
        assert window.activate_session_window("newer")
        qtbot.waitUntil(lambda: store["desktop_window"].get("session_id") == "newer")
        assert store["desktop_window"]["sidebar_collapsed"] is False
        assert store["desktop_window"]["workbench_visible"] is False
        assert not window._tab_panel._collapsed and not window.is_workbench_visible()
    finally:
        window._desktop_state.stop()
        window._desktop_state = None
