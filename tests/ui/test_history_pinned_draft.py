"""置顶草稿在真实单视图和隔离历史库中的生命周期。"""

import pytest

from tests.ui.test_unified_session_flow import flow  # noqa: F401


def _start_first(flow, monkeypatch, sid, text):
    """通过实际会话派发和权威引擎回调保存首问，不从 UI 重复写历史。"""
    host = flow["mw"]
    monkeypatch.setattr(host, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    host._on_send_clicked(text)
    flow["qtbot"].waitUntil(lambda: sid in flow["engines"] and bool(flow["engines"][sid].sent))
    runner = flow["backend"].session_runner(sid)
    runner.session.add_user_message(text)
    runner.engine.emit("user_added", runner.session)
    return runner


def _finish_first(flow, runner, sid):
    host = flow["mw"]
    flow["qtbot"].waitUntil(lambda: host.history_manager.get_session_header(sid) is not None)
    runner.engine.emit("messages_updated", runner.session.messages)
    runner.engine.emit("stream_finished", "")
    flow["qtbot"].waitUntil(lambda: not host._is_streaming)


def _submit_first(flow, monkeypatch, sid, text):
    runner = _start_first(flow, monkeypatch, sid, text)
    _finish_first(flow, runner, sid)


@pytest.mark.ui
def test_pinned_draft_first_save_and_reuse(flow, monkeypatch):
    from plugins.qt_frontend.capabilities.history_core import _session_history, _session_history_write, _session_manage
    from plugins.qt_frontend.capabilities.title_core import _session_title_commit

    host, tm = flow["mw"], flow["tm"]
    write = _session_history_write(host)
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
    _submit_first(flow, monkeypatch, sid, "首条消息")
    assert not draft.pin_on_first_save
    assert read["pinned_draft"]() == ""
    assert host.history_manager.get_pin_state(sid) is True
    assert host.history_manager.get_session_header(sid)["pinned"]
    assert write["set_pinned"](sid, False)
    host.backend.edit_session(
        draft, "replace_messages", messages=[*draft.messages, {"role": "assistant", "content": "回复"}]
    )
    host._write_session_history(draft)
    assert host.history_manager.get_pin_state(sid) is False
    assert not host.history_manager.get_session_header(sid)["pinned"]
    commit = _session_title_commit(host)
    assert commit(title="自动生成", session_id=sid)
    assert read["session"](sid)["title"] == "自动生成"
    assert write["rename"](sid, "重命名后")
    assert not commit(title="迟到自动标题", session_id=sid)
    assert read["session"](sid)["title"] == "重命名后"
    assert host.history_manager.get_session_header(sid)["title"] == "重命名后"
    assert draft.user_edited_title
    assert not host._rename_history_session_by_id(sid, "超" * 513)
    assert host.history_manager.get_session_header(sid)["title"] == "重命名后"
    assert draft.topic_summary == "重命名后"
    assert manage["new_pinned"]()
    assert read["pinned_draft"]() != sid
    assert host.history_manager.get_pin_state(sid) is False
    assert manage["new_temp"]()
    assert read["pinned_draft"]() == ""
    host.set_temp_scope(False)


@pytest.mark.ui
def test_custom_section_draft_first_save_and_reuse(flow, qtbot, monkeypatch):
    from importlib import import_module

    from plugins.qt_frontend.capabilities.history_core import _session_history, _session_manage

    host, tm = flow["mw"], flow["tm"]
    web = import_module("plugins.history-manager.ui.history_web_page")
    manage = _session_manage(host)
    read = _session_history(host)
    caps = {"session.manage": manage, "session.history": read}
    monkeypatch.setattr(web, "_api", caps.get)
    monkeypatch.setattr(web.HistoryPage, "_load_preferences", staticmethod(dict))
    monkeypatch.setattr(web.HistoryPage, "_save_preferences", lambda self: True)
    page = web.HistoryPage(context={"embedded": True})
    qtbot.addWidget(page)
    section = "custom:release"
    page._preferences["sections"] = [{"id": section, "name": "发布", "items": []}]
    assert page.rpc_new_in_section(section)["ok"]
    draft = host.session_manager.get_current_session()
    sid = draft.session_id
    flow["history_sids"].add(sid)
    assert page._data()["sectionDraft"] == {"id": sid, "section": section}
    assert host.history_manager.get_pin_state(sid) is None
    assert tm.enter_new_chat() is host
    assert not page._data()["sectionDraft"]
    assert page.rpc_new_in_section(section)["ok"]
    assert manage["new_pinned"]()
    assert not page._data()["sectionDraft"]
    assert page.rpc_new_in_section(section)["ok"]
    assert not read["pinned_draft"]()
    assert page._data()["sectionDraft"]["id"] == sid
    _submit_first(flow, monkeypatch, sid, "分区内首条消息")
    assert not page._data()["sectionDraft"]
    assert not read["section_draft"]()
    assert page._data()["preferences"]["sections"][0]["items"] == [sid]
    assert not host.history_manager.get_session_header(sid)["pinned"]


@pytest.mark.ui
def test_pin_survives_switch_before_first_user_event(flow, monkeypatch):
    from plugins.qt_frontend.capabilities.history_core import _session_history, _session_manage
    from tests.ui.test_unified_session_flow import _seed_session

    host = flow["mw"]
    monkeypatch.setattr(host, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    assert _session_manage(host)["new_pinned"]()
    sid = host.session_manager.get_current_session().session_id
    flow["history_sids"].add(sid)
    host._save_edited_title("手动草稿名")
    assert host.session_manager.get_current_session().topic_summary == "手动草稿名"
    assert host.history_manager.get_session_header(sid) is None
    other = "pin-switch-target"
    _seed_session(host, other, "切走", [{"role": "user", "content": "另一会话"}])
    flow["seeded"].add(other)
    host._on_send_clicked("首条提问")
    flow["qtbot"].waitUntil(lambda: sid in flow["engines"] and bool(flow["engines"][sid].sent))
    host._switch_to_session_by_id(other)
    runner = flow["backend"].session_runner(sid)
    runner.session.add_user_message("首条提问")
    runner.engine.emit("user_added", runner.session)
    assert host._current_session_id == other
    header = host.history_manager.get_session_header(sid)
    assert header["title"] == "手动草稿名" and header["user_edited_title"]
    assert not host.history_manager.rename_session(sid, "迟到的自动标题", manual=False)
    assert host.history_manager.get_pin_state(sid) is True
    assert host.history_manager.get_session_header(sid)["pinned"]
    assert host.history_manager.set_session_pinned(sid, False)
    runner.engine.emit("messages_updated", [*runner.session.messages, {"role": "assistant", "content": "回复"}])
    runner.engine.emit("stream_finished", "回复")
    flow["qtbot"].waitUntil(lambda: host.history_manager.get_session_messages(sid)[-1]["content"] == "回复")
    assert host.history_manager.get_pin_state(sid) is False
    host._switch_to_session_by_id(sid)
    flow["qtbot"].waitUntil(lambda: host.session_manager.get_current_session().session_id == sid)
    assert _session_history(host)["pinned_draft"]() == ""
    assert not host.session_manager.get_current_session().pin_on_first_save
    assert host.history_manager.get_pin_state(sid) is False


@pytest.mark.ui
def test_failed_pinned_first_save_retains_draft_until_commit(flow, monkeypatch):
    from plugins.qt_frontend.capabilities.history_core import _session_history, _session_manage

    host = flow["mw"]
    assert _session_manage(host)["new_pinned"]()
    sid = host.session_manager.get_current_session().session_id
    flow["history_sids"].add(sid)
    history = flow["backend"].history_manager
    original = history.save_session
    with monkeypatch.context() as patch:
        def reject(*args, **kwargs):
            if kwargs.get("session_id") == sid:
                return False
            return original(*args, **kwargs)
        patch.setattr(history, "save_session", reject)
        runner = _start_first(flow, patch, sid, "尚未落盘的首问")
        assert host.history_manager.get_session_header(sid) is None
        assert _session_history(host)["pinned_draft"]() == sid
    # 权威执行端再次提交，UI 此次看到真正已写入的首问才收敛草稿。
    flow["backend"]._persist_runner_session(runner.session)
    _finish_first(flow, runner, sid)
    assert host.history_manager.get_pin_state(sid) is True
    assert _session_history(host)["pinned_draft"]() == ""
