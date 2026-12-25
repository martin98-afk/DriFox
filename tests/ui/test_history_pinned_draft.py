"""置顶草稿在真实单视图和隔离历史库中的生命周期。"""

import pytest

from tests.ui.test_unified_session_flow import flow  # noqa: F401


@pytest.mark.ui
def test_pinned_draft_first_save_and_reuse(flow):
    from app.plugins.capabilities.providers.history_core import _session_history, _session_manage

    host, tm = flow["mw"], flow["tm"]
    manage = _session_manage(host)
    read = _session_history(host)
    assert manage["new_pinned"]()
    draft = host.session_manager.get_current_session()
    sid = draft.session_id
    flow["history_sids"].add(sid)
    assert read["pinned_draft"]() == sid
    assert host.history_manager.get_pin_state(sid) is None
    assert not manage["cancel_draft_pin"]("unrelated")
    assert manage["cancel_draft_pin"](sid)
    assert read["pinned_draft"]() == ""
    assert manage["new_pinned"]()
    assert tm.enter_new_chat() is host
    assert read["pinned_draft"]() == ""
    assert manage["new_pinned"]()
    assert read["pinned_draft"]() == sid
    draft.messages.append({"role": "user", "content": "首条消息"})
    host._on_user_added(draft)
    host._save_current_session_to_history()
    assert read["pinned_draft"]() == ""
    assert host.history_manager.get_pin_state(sid) is True
    assert host.session_store.get_session(sid)["pinned"]
    assert host.history_manager.set_session_pinned(sid, False)
    draft.messages.append({"role": "assistant", "content": "回复"})
    host._write_session_history(draft)
    assert host.history_manager.get_pin_state(sid) is False
    assert not host.session_store.get_session(sid)["pinned"]
    assert host._rename_history_session_by_id(sid, "重命名后")
    assert host.session_store.get_session(sid)["title"] == "重命名后"
    assert draft.user_edited_title
    assert manage["new_pinned"]()
    assert read["pinned_draft"]() != sid
    assert host.history_manager.get_pin_state(sid) is False
    assert manage["new_temp"]()
    assert read["pinned_draft"]() == ""
    host.set_temp_scope(False)
